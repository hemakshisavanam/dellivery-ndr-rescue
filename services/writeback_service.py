import json
import logging
from datetime import datetime, timezone
from typing import Any

from extensions import db
from models import Resolution, Shipment, TimelineEvent, Notification
from services.tms_client import TMSClient, TMSError

logger = logging.getLogger(__name__)


def add_timeline_event(
    shipment: Shipment,
    event_type: str,
    title: str,
    description: str = "",
    actor: str = "system",
    status: str = "info",
    metadata: dict[str, Any] | None = None,
) -> TimelineEvent:
    evt = TimelineEvent(
        shipment_id=shipment.id,
        awb=shipment.awb,
        event_type=event_type,
        title=title,
        description=description,
        actor=actor,
        status=status,
        metadata_json=json.dumps(metadata) if metadata else None,
    )
    db.session.add(evt)
    return evt


def add_notification(level: str, category: str, message: str, awb: str | None = None) -> Notification:
    notif = Notification(level=level, category=category, awb=awb, message=message)
    db.session.add(notif)
    return notif


def execute_writeback(
    shipment: Shipment,
    conversation_id: str | None,
    resolution_type: str,
    payload: dict[str, Any],
    *,
    customer_confirmed: bool = True,
    tms_client: TMSClient | None = None,
    idempotency_key: str | None = None,
) -> Resolution:
    """
    Create an idempotent Resolution record and execute the matching TMS write-back.
    Never double-books a reattempt or duplicate address update.
    """
    if not idempotency_key:
        if resolution_type == "reattempt":
            idempotency_key = f"reattempt-{shipment.awb}-{payload.get('date')}-{payload.get('slot')}"
        elif resolution_type == "address_update":
            idempotency_key = f"address-{shipment.awb}-{payload.get('pincode')}-{hash(payload.get('line1', '')) % 10000}"
        elif resolution_type == "prepaid":
            idempotency_key = f"prepaid-{shipment.awb}"
        elif resolution_type == "rto":
            idempotency_key = f"rto-{shipment.awb}"
        elif resolution_type == "opt_out":
            idempotency_key = f"optout-{shipment.awb}"
        else:
            idempotency_key = f"{resolution_type}-{shipment.awb}-{conversation_id or 'ops'}"

    existing = Resolution.query.filter_by(idempotency_key=idempotency_key).first()
    if existing and existing.tms_writeback_status == "success":
        logger.info("Idempotent hit: resolution %s already synced for %s", idempotency_key, shipment.awb)
        return existing

    res = existing or Resolution(
        idempotency_key=idempotency_key,
        shipment_id=shipment.id,
        conversation_id=conversation_id,
        awb=shipment.awb,
        resolution_type=resolution_type,
        status="confirmed" if customer_confirmed else "pending",
        customer_confirmed=customer_confirmed,
        payload_json=json.dumps(payload),
        tms_writeback_status="pending",
    )
    if not existing:
        db.session.add(res)
        db.session.flush()

    client = tms_client or TMSClient()

    try:
        if resolution_type == "reattempt":
            tms_resp = client.schedule_reattempt(
                awb=shipment.awb,
                date_str=payload["date"],
                slot=payload["slot"],
                note=payload.get("note", "Customer confirmed via NDR Rescue"),
                idempotency_key=idempotency_key,
            )
            shipment.status = "reattempt_scheduled"
            add_timeline_event(
                shipment, "reattempt_scheduled", "Re-attempt Scheduled",
                f"Scheduled for {payload['date']} ({payload['slot']}).",
                actor="tms", status="success", metadata=payload,
            )
            add_notification("success", "resolution", f"Re-attempt scheduled for {shipment.awb} ({payload['date']} {payload['slot']})", shipment.awb)

        elif resolution_type == "address_update":
            tms_resp = client.update_address(
                awb=shipment.awb,
                line1=payload["line1"],
                landmark=payload.get("landmark", ""),
                city=payload.get("city", shipment.city),
                pincode=payload["pincode"],
                idempotency_key=idempotency_key,
            )
            shipment.address_line1 = payload["line1"]
            shipment.landmark = payload.get("landmark", "")
            shipment.pincode = payload["pincode"]
            shipment.status = "address_updated"
            add_timeline_event(
                shipment, "address_updated", "Address Updated",
                f"Address updated with validated pincode {payload['pincode']}.",
                actor="tms", status="success", metadata={"pincode": payload["pincode"], "landmark": payload.get("landmark", "")},
            )
            add_notification("success", "resolution", f"Address updated for {shipment.awb} (PIN {payload['pincode']})", shipment.awb)

        elif resolution_type == "prepaid":
            tms_resp = client.convert_to_prepaid(awb=shipment.awb, idempotency_key=idempotency_key)
            shipment.payment_mode = "PREPAID"
            shipment.status = "prepaid_link_sent"
            add_timeline_event(
                shipment, "prepaid_requested", "Switched to Prepaid",
                "TMS triggered official prepaid payment link workflow.",
                actor="tms", status="success",
            )
            add_notification("success", "resolution", f"Prepaid conversion triggered for {shipment.awb}", shipment.awb)

        elif resolution_type == "rto":
            tms_resp = client.mark_rto(awb=shipment.awb, reason=payload.get("reason", "Customer refused/cancelled"), idempotency_key=idempotency_key)
            shipment.status = "rto_initiated"
            add_timeline_event(
                shipment, "rto_marked", "Marked for RTO",
                f"Reason: {payload.get('reason', 'Customer refused/cancelled')}",
                actor="tms", status="warning",
            )
            add_notification("warning", "rto", f"RTO marked for {shipment.awb}", shipment.awb)

        elif resolution_type == "opt_out":
            tms_resp = client.opt_out(awb=shipment.awb, idempotency_key=idempotency_key)
            shipment.is_opted_out = True
            shipment.status = "opted_out"
            add_timeline_event(
                shipment, "opt_out", "Customer Opted Out",
                "Customer sent STOP. All automated messaging halted permanently.",
                actor="customer", status="warning",
            )
            add_notification("warning", "opt_out", f"Opt-out (STOP) recorded for {shipment.awb}", shipment.awb)

        else:
            res.tms_writeback_status = "skipped"
            res.status = "synced"
            db.session.commit()
            return res

        res.tms_writeback_status = "success"
        res.status = "synced"
        res.tms_response_json = json.dumps(tms_resp)
        res.last_error = None
        shipment.tms_last_synced_at = datetime.now(timezone.utc)
        db.session.commit()
        return res

    except TMSError as exc:
        logger.error("TMS writeback failed for %s (%s): %s", shipment.awb, resolution_type, exc)
        res.tms_writeback_status = "failed"
        res.status = "failed"
        res.retry_count += 1
        res.last_error = str(exc)[:500]
        add_timeline_event(
            shipment, "writeback_failed", "TMS Write-back Failed",
            f"{resolution_type} write failed (retry {res.retry_count}): {str(exc)[:180]}",
            actor="tms", status="error",
        )
        add_notification("error", "writeback_failure", f"TMS write-back failed for {shipment.awb} ({resolution_type})", shipment.awb)
        db.session.commit()
        return res
