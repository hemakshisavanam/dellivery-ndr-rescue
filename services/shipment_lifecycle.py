"""
Centralized Shipment Lifecycle State Machine.
Enforces valid state transitions, blocks invalid jumps (e.g., delivered -> ndr_open,
opted_out -> out_for_reattempt), and records previous_status / new_status on every
TimelineEvent and AuditLog entry.
"""
from datetime import datetime, timezone
from typing import Any

from extensions import db
from models import AuditLog, Shipment, TimelineEvent


class InvalidTransitionError(ValueError):
    """Raised when an illegal shipment status transition is attempted."""


ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "shipment_imported": {"registered", "in_transit", "ndr_open", "cancelled"},
    "registered": {"in_transit", "out_for_delivery", "ndr_open", "cancelled"},
    "in_transit": {"out_for_delivery", "ndr_open", "escalated", "cancelled"},
    "out_for_delivery": {"delivered", "ndr_open", "rto_initiated", "escalated"},
    "ndr_open": {
        "reattempt_scheduled",
        "address_updated",
        "prepaid_link_sent",
        "agent_assigned",
        "out_for_reattempt",
        "escalated",
        "rto_initiated",
        "opted_out",
        "cancelled",
    },
    "address_updated": {
        "reattempt_scheduled",
        "agent_assigned",
        "out_for_reattempt",
        "escalated",
        "rto_initiated",
        "opted_out",
    },
    "prepaid_link_sent": {
        "reattempt_scheduled",
        "agent_assigned",
        "out_for_reattempt",
        "escalated",
        "rto_initiated",
        "opted_out",
    },
    "reattempt_scheduled": {
        "agent_assigned",
        "out_for_reattempt",
        "delivered",
        "ndr_open",
        "escalated",
        "rto_initiated",
        "opted_out",
    },
    "agent_assigned": {
        "out_for_reattempt",
        "delivered",
        "ndr_open",
        "reattempt_scheduled",
        "escalated",
        "rto_initiated",
        "opted_out",
    },
    "out_for_reattempt": {
        "delivered",
        "ndr_open",
        "reattempt_scheduled",
        "rto_initiated",
        "escalated",
    },
    "escalated": {
        "reattempt_scheduled",
        "address_updated",
        "prepaid_link_sent",
        "agent_assigned",
        "out_for_reattempt",
        "delivered",
        "rto_initiated",
        "opted_out",
        "cancelled",
    },
    # Terminal states — no arbitrary reopening
    "delivered": set(),
    "rto_initiated": set(),
    "opted_out": set(),
    "cancelled": set(),
}

TERMINAL_STATES = {"delivered", "rto_initiated", "opted_out", "cancelled"}


def get_allowed_next_statuses(current_status: str) -> list[str]:
    return sorted(ALLOWED_TRANSITIONS.get(current_status, set()))


def transition_shipment_status(
    shipment: Shipment,
    new_status: str,
    *,
    actor: str = "system",
    user_id: int | None = None,
    reason: str = "",
    event_type: str = "status_transition",
    title: str | None = None,
    commit: bool = False,
    metadata: dict[str, Any] | None = None,
) -> TimelineEvent:
    """Validate and apply a shipment status transition with full timeline + audit logging."""
    prev = shipment.status
    target = (new_status or "").strip().lower()

    if target == prev:
        evt = TimelineEvent(
            shipment_id=shipment.id,
            awb=shipment.awb,
            event_type=event_type,
            previous_status=prev,
            new_status=target,
            title=title or f"Status Confirmed: {target}",
            description=reason or f"Shipment remains in {target}.",
            actor=actor,
            status="info",
        )
        db.session.add(evt)
        if commit:
            db.session.commit()
        return evt

    allowed = ALLOWED_TRANSITIONS.get(prev)
    if allowed is None or target not in allowed:
        raise InvalidTransitionError(
            f"Invalid transition '{prev}' -> '{target}'. Allowed: {sorted(allowed or [])}"
        )

    shipment.status = target
    shipment.updated_at = datetime.now(timezone.utc)
    if target == "opted_out":
        shipment.is_opted_out = True

    import json
    evt_level = "success" if target in ("delivered", "reattempt_scheduled", "address_updated", "prepaid_link_sent") else (
        "warning" if target in ("rto_initiated", "opted_out", "escalated", "ndr_open", "cancelled") else "info"
    )
    evt = TimelineEvent(
        shipment_id=shipment.id,
        awb=shipment.awb,
        event_type=event_type,
        previous_status=prev,
        new_status=target,
        title=title or f"Status Changed: {prev} → {target}",
        description=reason or f"Transitioned from {prev} to {target}.",
        actor=actor,
        status=evt_level,
        metadata_json=json.dumps(metadata) if metadata else None,
    )
    db.session.add(evt)
    db.session.add(
        AuditLog(
            user_id=user_id,
            action="shipment_status_transition",
            entity_type="shipment",
            entity_id=shipment.awb,
            details_masked=f"{prev} -> {target} ({reason[:100]})",
        )
    )
    if commit:
        db.session.commit()
    return evt
