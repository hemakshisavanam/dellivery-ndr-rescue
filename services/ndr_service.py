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
    """Repeatable, idempotent bulk import of the official 2,000-row ndr_events.jsonl."""
    imported = 0
    skipped = 0
    with open(file_path, "r", encoding="utf-8") as f:
        for idx, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            _, _, is_new = upsert_ndr_record(record, source=source, commit=False)
            if is_new:
                imported += 1
            else:
                skipped += 1
            if idx % 250 == 0:
                db.session.commit()
    db.session.commit()
    return {"imported": imported, "skipped": skipped, "total": imported + skipped}
