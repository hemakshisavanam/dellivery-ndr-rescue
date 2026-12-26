from datetime import datetime, timezone
from sqlalchemy import func

from extensions import db
from models import AuditLog, DeliveryAttempt, ProofOfDelivery, Shipment, ShipmentAssignment, User
from services.agents import create_all_agents
from services.shipment_lifecycle import InvalidTransitionError, transition_shipment_status
from services.writeback_service import add_notification, add_timeline_event


def get_agent_workloads() -> list[dict]:
    """Return active delivery agents with their current active assignment counts."""
    agents = User.query.filter(User.role == "agent", User.is_active_user.is_(True)).order_by(User.id.asc()).all()
    counts = dict(
        db.session.query(ShipmentAssignment.agent_user_id, func.count(ShipmentAssignment.id))
        .filter(ShipmentAssignment.status == "active")
        .group_by(ShipmentAssignment.agent_user_id)
        .all()
    )
    return [
        {
            "id": a.id,
            "name": a.name,
            "email": a.email,
            "is_active": a.is_active_user,
            "active_count": int(counts.get(a.id, 0)),
        }
        for a in agents
    ]


def assign_shipment(
    shipment: Shipment,
    agent_user_id: int | None,
    *,
    assigned_by_user_id: int | None = None,
    notes: str = "",
) -> ShipmentAssignment:
    """
    Assign or reassign a shipment to an active delivery agent.
    Uses SLAPriorityAgent + ShipmentAssignmentAgent + NotificationAgent.
    Prevents assigning to inactive agents and prevents duplicate active assignments.
    """
    agents = create_all_agents()
    sla_res = agents["sla_priority"].run(
        {"attempt_no": shipment.attempt_no, "cod_amount": shipment.cod_amount, "ndr_reason": shipment.ndr_reason},
        shipment_id=shipment.id, awb=shipment.awb,
        task_description="Compute SLA priority for assignment",
    )
    priority = sla_res.data.get("priority", "normal")

    if agent_user_id is None:
        candidates = get_agent_workloads()
        pick = agents["shipment_assignment"].run(
            {"candidates": candidates},
            shipment_id=shipment.id, awb=shipment.awb,
            task_description="Auto-select least-loaded active delivery agent",
        )
        if not pick.data.get("assigned"):
            raise ValueError("No active delivery agents available.")
        agent_user_id = int(pick.data["agent_user_id"])

    agent = db.session.get(User, agent_user_id)
    if not agent or not agent.is_active_user:
        raise ValueError("Cannot assign shipment to an inactive or missing agent.")
    if agent.role not in ("agent", "ops_lead", "admin"):
        raise ValueError("Selected user does not have delivery assignment permissions.")

    # Prevent duplicate active assignment to the same agent
    existing_same = ShipmentAssignment.query.filter_by(
        shipment_id=shipment.id, agent_user_id=agent.id, status="active"
    ).first()
    if existing_same:
        return existing_same

    # Mark any previous active assignment as reassigned
    prev_actives = ShipmentAssignment.query.filter_by(shipment_id=shipment.id, status="active").all()
    for prev in prev_actives:
        prev.status = "reassigned"

    assignment = ShipmentAssignment(
        shipment_id=shipment.id,
        awb=shipment.awb,
        agent_user_id=agent.id,
        assigned_by_user_id=assigned_by_user_id,
        status="active",
        priority=priority,
        notes=(notes or "")[:250],
    )
    db.session.add(assignment)
    if shipment.status not in ("delivered", "rto_initiated", "opted_out", "cancelled"):
        transition_shipment_status(
            shipment,
            "agent_assigned",
            actor="human" if assigned_by_user_id else "ai",
            user_id=assigned_by_user_id,
            reason=f"Assigned to {agent.name} (priority={priority}).",
            event_type="agent_assigned",
            title="Delivery Agent Assigned",
        )
    notif_msg = f"Shipment {shipment.awb} assigned to {agent.name} ({priority})."
    agents["notification"].run(
        {"message": notif_msg},
        shipment_id=shipment.id, awb=shipment.awb,
        task_description="Notify desk & assigned agent",
    )
    add_notification("info", "assignment", notif_msg, shipment.awb)
    db.session.add(
        AuditLog(
            user_id=assigned_by_user_id,
            action="assign_shipment",
            entity_type="shipment",
            entity_id=shipment.awb,
            details_masked=f"agent={agent.id} priority={priority}",
        )
    )
    db.session.commit()
    return assignment


def record_delivery_attempt(
    shipment: Shipment,
    agent: User,
    outcome: str,
    *,
    failure_reason: str = "",
    remarks: str = "",
    pod_reference: str = "",
) -> DeliveryAttempt:
    """
    Record a field delivery attempt outcome and update shipment lifecycle safely.
    Never marks delivered unless outcome == 'delivered'.
    """
    allowed = {"delivered", "failed", "rescheduled", "refused", "customer_unavailable"}
    outcome = (outcome or "").strip().lower()
    if outcome not in allowed:
        raise ValueError(f"Invalid outcome. Allowed: {', '.join(sorted(allowed))}")

    next_attempt_no = (shipment.delivery_attempts.count() or 0) + max(1, shipment.attempt_no)
    attempt = DeliveryAttempt(
        shipment_id=shipment.id,
        awb=shipment.awb,
        agent_user_id=agent.id,
        attempt_no=next_attempt_no,
        outcome=outcome,
        failure_reason=(failure_reason or "")[:120],
        remarks=(remarks or "")[:250],
        pod_reference=(pod_reference or "")[:180],
    )
    db.session.add(attempt)
    db.session.flush()
    shipment.attempt_no = next_attempt_no

    if outcome == "delivered":
        if pod_reference:
            db.session.add(
                ProofOfDelivery(
                    shipment_id=shipment.id,
                    awb=shipment.awb,
                    delivery_attempt_id=attempt.id,
                    reference_code=pod_reference[:120],
                    received_by=shipment.customer_name,
                    notes=(remarks or "")[:250],
                )
            )
        new_status = "delivered"
        for a in ShipmentAssignment.query.filter_by(shipment_id=shipment.id, status="active").all():
            a.status = "completed"
            a.completed_at = datetime.now(timezone.utc)
        title = "Delivered Successfully"
    elif outcome == "refused":
        new_status = "rto_initiated"
        title = "Delivery Refused at Door"
    elif outcome == "rescheduled":
        new_status = "reattempt_scheduled"
        title = "Re-attempt Requested by Field Agent"
    else:
        new_status = "ndr_open"
        title = f"Field Delivery Attempt Failed ({outcome})"

    transition_shipment_status(
        shipment,
        new_status,
        actor="human",
        user_id=agent.id,
        reason=f"Agent {agent.name}: {failure_reason or remarks or outcome}",
        event_type=f"field_{outcome}",
        title=title,
    )
    add_notification("success" if outcome == "delivered" else "warning", "field_attempt", f"{shipment.awb}: {title}", shipment.awb)
    db.session.add(
        AuditLog(
            user_id=agent.id,
            action="delivery_attempt",
            entity_type="shipment",
            entity_id=shipment.awb,
            details_masked=f"outcome={outcome} attempt={next_attempt_no}",
        )
    )
    db.session.commit()
    return attempt


def get_optimized_agent_route(agent_user_id: int) -> list[dict]:
    """Use RouteOptimizationAgent to group an agent's active deliveries by city/pincode zone."""
    active = ShipmentAssignment.query.filter_by(agent_user_id=agent_user_id, status="active").all()
    if not active:
        return []
    stops = [
        {"awb": a.awb, "city": a.shipment.city, "pincode": a.shipment.pincode, "priority": a.priority}
        for a in active
    ]
    agents = create_all_agents()
    res = agents["route_optimization"].run(
        {"stops": stops},
        awb=stops[0]["awb"],
        task_description=f"Group {len(stops)} active stop(s) by city/pincode zone",
    )
    ordered_awbs = res.data.get("ordered_awbs", [])
    by_awb = {s["awb"]: s for s in stops}
    db.session.commit()
    return [by_awb[awb] for awb in ordered_awbs if awb in by_awb]


def get_workforce_performance() -> list[dict]:
    """Real database-backed performance metrics for every delivery agent."""
    agents = User.query.filter(User.role == "agent").order_by(User.id.asc()).all()
    results = []
    for a in agents:
        total_assigned = ShipmentAssignment.query.filter_by(agent_user_id=a.id).count()
        pending_workload = ShipmentAssignment.query.filter_by(agent_user_id=a.id, status="active").count()
        completed_rows = ShipmentAssignment.query.filter_by(agent_user_id=a.id, status="completed").all()
        completed = len(completed_rows)

        total_attempts = DeliveryAttempt.query.filter_by(agent_user_id=a.id).count()
        successful_deliveries = DeliveryAttempt.query.filter_by(agent_user_id=a.id, outcome="delivered").count()
        failed_attempts = DeliveryAttempt.query.filter(
            DeliveryAttempt.agent_user_id == a.id,
            DeliveryAttempt.outcome != "delivered",
        ).count()
        success_rate = round((successful_deliveries / total_attempts) * 100, 1) if total_attempts > 0 else None

        durations_min = [
            (r.completed_at - r.assigned_at).total_seconds() / 60.0
            for r in completed_rows
            if r.completed_at and r.assigned_at
        ]
        avg_completion_min = round(sum(durations_min) / len(durations_min), 1) if durations_min else None

        results.append({
            "id": a.id,
            "name": a.name,
            "email": a.email,
            "is_active": a.is_active_user,
            "total_assigned": total_assigned,
            "pending_workload": pending_workload,
            "completed": completed,
            "total_attempts": total_attempts,
            "successful_deliveries": successful_deliveries,
            "failed_attempts": failed_attempts,
            "success_rate_pct": success_rate,
            "avg_completion_min": avg_completion_min,
        })
    return results
