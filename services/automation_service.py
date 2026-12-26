"""
Phase 8 – Background Automation, SLA Monitoring, Safe Retry Runner, and
Notification Center helpers. All operations use real DB records and preserve
idempotency / STOP opt-out rules.
"""
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from extensions import db
from models import (
    BackgroundJobRun,
    Conversation,
    Escalation,
    NDREvent,
    Notification,
    Resolution,
)
from services.conversation_service import send_single_reminder
from services.ndr_service import upsert_ndr_record
from services.tms_client import TMSClient, TMSError
from services.writeback_service import add_notification, execute_writeback


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _create_unique_notification(level: str, category: str, message: str, awb: str | None = None) -> bool:
    """Create a notification unless an unread alert for the same (awb, category) already exists."""
    exists = Notification.query.filter_by(awb=awb, category=category, is_read=False).first()
    if exists:
        return False
    add_notification(level, category, message, awb)
    return True


def compute_sla_summary(warning_hours: float = 1.0, breach_hours: float = 2.0) -> dict[str, Any]:
    """Compute real SLA approaching / breached counts from open NDR timestamps."""
    now = datetime.now(timezone.utc)
    open_ndrs = NDREvent.query.filter_by(status="open").all()
    approaching = 0
    breached = 0
    on_track = 0
    breached_awbs: list[str] = []

    for ndr in open_ndrs:
        age_hours = (now - _ensure_utc(ndr.attempted_at)).total_seconds() / 3600.0
        if age_hours >= breach_hours:
            breached += 1
            if len(breached_awbs) < 20:
                breached_awbs.append(ndr.awb)
        elif age_hours >= warning_hours:
            approaching += 1
        else:
            on_track += 1

    return {
        "warning_hours": warning_hours,
        "breach_hours": breach_hours,
        "open_ndrs": len(open_ndrs),
        "on_track": on_track,
        "approaching": approaching,
        "breached": breached,
        "breached_awbs": breached_awbs,
        "pending_sync": Resolution.query.filter_by(tms_writeback_status="pending").count(),
        "failed_sync": Resolution.query.filter_by(tms_writeback_status="failed").count(),
        "unread_notifications": Notification.query.filter_by(is_read=False).count(),
    }


def _track_job(job_name: str, job_type: str, triggered_by: str, fn) -> BackgroundJobRun:
    job = BackgroundJobRun(
        job_name=job_name,
        job_type=job_type,
        status="running",
        triggered_by=triggered_by,
    )
    db.session.add(job)
    db.session.commit()

    t0 = time.perf_counter()
    try:
        summary = fn()
        job.status = "completed"
        job.result_summary = json.dumps(summary, default=str)[:1000]
        job.error_message = None
    except Exception as exc:
        job.status = "failed"
        job.error_message = str(exc)[:500]
    finally:
        job.duration_ms = (time.perf_counter() - t0) * 1000.0
        job.completed_at = datetime.now(timezone.utc)
        db.session.commit()
    return job


def run_sla_monitor(
    *,
    warning_hours: float = 1.0,
    breach_hours: float = 2.0,
    triggered_by: str = "system",
    max_alerts: int = 25,
) -> BackgroundJobRun:
    def _exec():
        summary = compute_sla_summary(warning_hours=warning_hours, breach_hours=breach_hours)
        alerts_created = 0
        for awb in summary["breached_awbs"][:max_alerts]:
            if _create_unique_notification(
                "error", "sla_breached", f"SLA breached (>{breach_hours}h open) for {awb}", awb
            ):
                alerts_created += 1
        db.session.commit()
        return {**summary, "alerts_created": alerts_created}

    return _track_job("SLA Monitoring Sweep", "sla_monitor", triggered_by, _exec)


def run_retry_failed_writebacks(
    *,
    max_retries: int = 3,
    tms_client: TMSClient | None = None,
    triggered_by: str = "system",
) -> BackgroundJobRun:
    def _exec():
        failed = Resolution.query.filter_by(tms_writeback_status="failed").all()
        succeeded = 0
        still_failed = 0
        escalated = 0

        for res in failed:
            if res.retry_count >= max_retries:
                exists_esc = Escalation.query.filter_by(awb=res.awb, status="open").first()
                if not exists_esc:
                    db.session.add(
                        Escalation(
                            shipment_id=res.shipment_id,
                            awb=res.awb,
                            conversation_id=res.conversation_id,
                            reason=f"TMS {res.resolution_type} exceeded max retries ({max_retries})",
                            status="open",
                        )
                    )
                    _create_unique_notification(
                        "error", "escalation",
                        f"TMS write-back escalated after {max_retries} retries for {res.awb}",
                        res.awb,
                    )
                    escalated += 1
                continue

            updated = execute_writeback(
                res.shipment,
                res.conversation_id,
                res.resolution_type,
                res.payload,
                customer_confirmed=res.customer_confirmed,
                tms_client=tms_client,
                idempotency_key=res.idempotency_key,
            )
            if updated.tms_writeback_status == "success":
                succeeded += 1
            else:
                still_failed += 1

        db.session.commit()
        return {"checked": len(failed), "succeeded": succeeded, "still_failed": still_failed, "escalated": escalated}

    return _track_job("Failed TMS Write-back Retry", "retry_writebacks", triggered_by, _exec)


def run_reminder_sweep(
    *,
    inactive_minutes: int = 30,
    triggered_by: str = "system",
    limit: int = 50,
) -> BackgroundJobRun:
    def _exec():
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=inactive_minutes)
        candidates = (
            Conversation.query.filter(
                Conversation.is_eval.is_(False),
                Conversation.is_opted_out.is_(False),
                Conversation.handler_mode == "ai",
                Conversation.status.in_(("active", "awaiting_confirmation")),
                Conversation.last_message_at <= cutoff,
            )
            .limit(limit)
            .all()
        )
        sent = 0
        escalated = 0
        skipped = 0
        for conv in candidates:
            result = send_single_reminder(conv)
            if result.get("sent"):
                sent += 1
            elif result.get("escalated"):
                escalated += 1
            else:
                skipped += 1
        return {"checked": len(candidates), "sent": sent, "escalated": escalated, "skipped": skipped}

    return _track_job("Inactive Conversation Reminder Sweep", "reminder_sweep", triggered_by, _exec)


def run_tms_poll_job(*, triggered_by: str = "system", max_pages: int = 2) -> BackgroundJobRun:
    def _exec():
        client = TMSClient()
        events = client.fetch_all_ndrs(status="open", max_pages=max_pages)
        imported = 0
        for rec in events:
            if isinstance(rec, dict) and rec.get("awb"):
                _, _, is_new = upsert_ndr_record(rec, source="tms_poll", commit=False)
                if is_new:
                    imported += 1
        db.session.commit()
        return {"fetched": len(events), "imported": imported}

    return _track_job("TMS NDR Feed Poll", "tms_poll", triggered_by, _exec)
