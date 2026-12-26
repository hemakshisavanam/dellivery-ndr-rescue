import json
from datetime import datetime, timezone
from typing import Any

from extensions import db
from models import Shipment, NDREvent
from services.pii_service import mask_phone, mask_log_text
from services.writeback_service import add_timeline_event


def _parse_iso(ts: str | None) -> datetime:
    if not ts:
        return datetime.now(timezone.utc)
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)


def upsert_ndr_record(record: dict[str, Any], source: str = "dataset", commit: bool = False) -> tuple[Shipment, NDREvent, bool]:
    """Idempotently ingest a single NDR event record matching the official 12-key schema."""
    ndr_id = str(record.get("ndr_id") or f"NDR-{record.get('awb')}")
    awb = str(record["awb"])
    customer = record.get("customer") or {}
    address = record.get("address") or {}

    shipment = Shipment.query.filter_by(awb=awb).first()
    created_shipment = False
    if not shipment:
        phone_raw = str(customer.get("phone") or "")
        shipment = Shipment(
            awb=awb,
            brand=record.get("brand", "Unknown"),
            status="ndr_open",
            ndr_reason=record.get("reason_code", "CUSTOMER_NOT_REACHABLE"),
            courier_remark=record.get("courier_remark"),
            attempt_no=int(record.get("attempt_no") or 1),
            payment_mode=record.get("payment_mode", "COD"),
            cod_amount=int(record.get("cod_amount") or 0),
            customer_name=customer.get("name", "Customer"),
            customer_phone_raw=phone_raw,
            customer_phone_masked=mask_phone(phone_raw),
            preferred_language=customer.get("preferred_language"),
            address_line1=address.get("line1", "Unknown"),
            city=address.get("city", "Unknown"),
            pincode=str(address.get("pincode") or ""),
            items_json=json.dumps(record.get("items") or []),
            source=source,
        )
        db.session.add(shipment)
        db.session.flush()
        created_shipment = True
        add_timeline_event(
            shipment, "shipment_created", "Shipment Imported",
            f"{shipment.brand} COD shipment (₹{shipment.cod_amount}) imported from {source}.",
            actor="system", status="info",
        )

    existing_event = NDREvent.query.filter_by(ndr_id=ndr_id).first()
    if existing_event:
        return shipment, existing_event, False

    safe_payload = {
        "ndr_id": ndr_id,
        "awb": awb,
        "reason_code": record.get("reason_code"),
        "courier_remark": record.get("courier_remark"),
        "city": address.get("city"),
        "pincode": address.get("pincode"),
        "phone": mask_phone(customer.get("phone")),
    }
    ndr = NDREvent(
        ndr_id=ndr_id,
        shipment_id=shipment.id,
        awb=awb,
        reason_code=record.get("reason_code", "CUSTOMER_NOT_REACHABLE"),
        courier_remark=record.get("courier_remark"),
        attempt_no=int(record.get("attempt_no") or 1),
        attempted_at=_parse_iso(record.get("attempted_at")),
        status="open",
        raw_payload_masked=mask_log_text(json.dumps(safe_payload)),
        source=source,
    )
    db.session.add(ndr)
    add_timeline_event(
        shipment, "ndr_received", "NDR Event Received",
        f"Attempt #{ndr.attempt_no}: {ndr.reason_code} — {ndr.courier_remark or 'No remark'}",
        actor="tms", status="warning",
    )

    if commit:
        db.session.commit()
    return shipment, ndr, created_shipment or True


def import_ndr_jsonl(file_path: str, source: str = "dataset") -> dict[str, int]:
    """
    Fast, repeatable, idempotent bulk import of the official 2,000-row ndr_events.jsonl.
    Preloads existing AWBs and NDR IDs in 2 queries so PostgreSQL imports finish in ~1-2s
    without hitting HTTP timeouts on Render.
    """
    from models import TimelineEvent

    existing_awbs = {r[0]: r[1] for r in Shipment.query.with_entities(Shipment.awb, Shipment.id).all()}
    existing_ndr_ids = {r[0] for r in NDREvent.query.with_entities(NDREvent.ndr_id).all()}

    records = []
    with open(file_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

    new_shipments = []
    seen_new_awbs = set()
    for rec in records:
        awb = str(rec["awb"])
        if awb in existing_awbs or awb in seen_new_awbs:
            continue
        seen_new_awbs.add(awb)
        customer = rec.get("customer") or {}
        address = rec.get("address") or {}
        phone_raw = str(customer.get("phone") or "")
        new_shipments.append(
            Shipment(
                awb=awb,
                brand=rec.get("brand", "Unknown"),
                status="ndr_open",
                ndr_reason=rec.get("reason_code", "CUSTOMER_NOT_REACHABLE"),
                courier_remark=rec.get("courier_remark"),
                attempt_no=int(rec.get("attempt_no") or 1),
                payment_mode=rec.get("payment_mode", "COD"),
                cod_amount=int(rec.get("cod_amount") or 0),
                customer_name=customer.get("name", "Customer"),
                customer_phone_raw=phone_raw,
                customer_phone_masked=mask_phone(phone_raw),
                preferred_language=customer.get("preferred_language"),
                address_line1=address.get("line1", "Unknown"),
                city=address.get("city", "Unknown"),
                pincode=str(address.get("pincode") or ""),
                items_json=json.dumps(rec.get("items") or []),
                source=source,
            )
        )

    if new_shipments:
        db.session.bulk_save_objects(new_shipments)
        db.session.commit()
        existing_awbs = {r[0]: r[1] for r in Shipment.query.with_entities(Shipment.awb, Shipment.id).all()}

    new_events = []
    new_timelines = []
    imported = 0
    skipped = 0

    for rec in records:
        awb = str(rec["awb"])
        ndr_id = str(rec.get("ndr_id") or f"NDR-{awb}")
        if ndr_id in existing_ndr_ids:
            skipped += 1
            continue
        ship_id = existing_awbs.get(awb)
        if not ship_id:
            skipped += 1
            continue
        existing_ndr_ids.add(ndr_id)
        customer = rec.get("customer") or {}
        address = rec.get("address") or {}
        safe_payload = {
            "ndr_id": ndr_id,
            "awb": awb,
            "reason_code": rec.get("reason_code"),
            "courier_remark": rec.get("courier_remark"),
            "city": address.get("city"),
            "pincode": address.get("pincode"),
            "phone": mask_phone(customer.get("phone")),
        }
        attempt_no = int(rec.get("attempt_no") or 1)
        reason_code = rec.get("reason_code", "CUSTOMER_NOT_REACHABLE")
        remark = rec.get("courier_remark")
        new_events.append(
            NDREvent(
                ndr_id=ndr_id,
                shipment_id=ship_id,
                awb=awb,
                reason_code=reason_code,
                courier_remark=remark,
                attempt_no=attempt_no,
                attempted_at=_parse_iso(rec.get("attempted_at")),
                status="open",
                raw_payload_masked=mask_log_text(json.dumps(safe_payload)),
                source=source,
            )
        )
        new_timelines.append(
            TimelineEvent(
                shipment_id=ship_id,
                awb=awb,
                event_type="ndr_received",
                title="NDR Event Received",
                description=f"Attempt #{attempt_no}: {reason_code} — {remark or 'No remark'}",
                actor="tms",
                status="warning",
            )
        )
        imported += 1

    if new_events:
        db.session.bulk_save_objects(new_events)
    if new_timelines:
        db.session.bulk_save_objects(new_timelines)
    db.session.commit()
    return {"imported": imported, "skipped": skipped, "total": imported + skipped}
