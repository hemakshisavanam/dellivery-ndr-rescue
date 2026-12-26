from collections import Counter
from flask import current_app
from sqlalchemy import func
from extensions import db
from models import Shipment, NDREvent, Conversation, Message, Resolution


def get_dashboard_metrics() -> dict:
    """Live database-backed KPIs (no hardcoded numbers)."""
    total_shipments = db.session.query(func.count(Shipment.id)).scalar() or 0
    total_ndrs = db.session.query(func.count(NDREvent.id)).scalar() or 0
    open_ndrs = db.session.query(func.count(NDREvent.id)).filter(NDREvent.status == "open").scalar() or 0
    customers_contacted = db.session.query(func.count(Conversation.id)).filter(Conversation.is_eval.is_(False)).scalar() or 0

    replied_subq = (
        db.session.query(Message.conversation_id)
        .filter(Message.sender == "customer")
        .distinct()
        .subquery()
    )
    customer_responses = (
        db.session.query(func.count(Conversation.id))
        .filter(Conversation.is_eval.is_(False), Conversation.id.in_(db.session.query(replied_subq.c.conversation_id)))
        .scalar()
        or 0
    )

    rescued_types = ("reattempt", "address_update", "prepaid")
    rescued = (
        db.session.query(func.count(Resolution.id))
        .filter(Resolution.resolution_type.in_(rescued_types), Resolution.tms_writeback_status == "success")
        .scalar()
        or 0
    )
    rto_cases = (
        db.session.query(func.count(Shipment.id))
        .filter(Shipment.status == "rto_initiated")
        .scalar()
        or 0
    )
    resolved_count = (
        db.session.query(func.count(Conversation.id))
        .filter(Conversation.is_eval.is_(False), Conversation.status == "resolved")
        .scalar()
        or 0
    )
    pending_conversations = (
        db.session.query(func.count(Conversation.id))
        .filter(Conversation.is_eval.is_(False), Conversation.status.in_(("active", "awaiting_confirmation")))
        .scalar()
        or 0
    )
    escalations = (
        db.session.query(func.count(Conversation.id))
        .filter(Conversation.is_eval.is_(False), Conversation.status == "escalated")
        .scalar()
        or 0
    )
    opt_outs = db.session.query(func.count(Shipment.id)).filter(Shipment.is_opted_out.is_(True)).scalar() or 0
    writeback_failures = (
        db.session.query(func.count(Resolution.id))
        .filter(Resolution.tms_writeback_status == "failed")
        .scalar()
        or 0
    )

    # Estimated unit economics (explicitly labeled as estimated)
    ai_msgs = db.session.query(func.count(Message.id)).filter(Message.sender == "ai").scalar() or 0
    ai_cost = current_app.config.get("ESTIMATED_AI_COST_PER_MSG", 0.15)
    ch_cost = current_app.config.get("ESTIMATED_CHANNEL_COST_PER_MSG", 0.45)
    total_est_cost = round(ai_msgs * (ai_cost + ch_cost), 2)
    cost_per_rescued = round(total_est_cost / rescued, 2) if rescued > 0 else 0.0
    est_savings_min = round(rescued * current_app.config.get("RTO_LOSS_MIN_INR", 150), 0)
    est_savings_max = round(rescued * current_app.config.get("RTO_LOSS_MAX_INR", 200), 0)

    # Distributions
    reason_rows = db.session.query(NDREvent.reason_code, func.count(NDREvent.id)).group_by(NDREvent.reason_code).all()
    brand_rows = db.session.query(Shipment.brand, func.count(Shipment.id)).group_by(Shipment.brand).order_by(func.count(Shipment.id).desc()).all()
    lang_rows = db.session.query(Shipment.preferred_language, func.count(Shipment.id)).group_by(Shipment.preferred_language).all()
    res_rows = db.session.query(Resolution.resolution_type, func.count(Resolution.id)).group_by(Resolution.resolution_type).all()
    city_rows = db.session.query(Shipment.city, func.count(Shipment.id)).group_by(Shipment.city).order_by(func.count(Shipment.id).desc()).all()

    return {
        "kpis": {
            "total_shipments": total_shipments,
            "total_ndrs": total_ndrs,
            "open_ndrs": open_ndrs,
            "customers_contacted": customers_contacted,
            "customer_responses": customer_responses,
            "resolved": resolved_count,
            "rescued_shipments": rescued,
            "rto_cases": rto_cases,
            "pending_conversations": pending_conversations,
            "escalations": escalations,
            "opt_outs": opt_outs,
            "writeback_failures": writeback_failures,
        },
        "economics_estimated": {
            "total_ai_messages": ai_msgs,
            "estimated_total_cost_inr": total_est_cost,
            "cost_per_rescued_inr": cost_per_rescued,
            "estimated_savings_min_inr": est_savings_min,
            "estimated_savings_max_inr": est_savings_max,
        },
        "distributions": {
            "ndr_reasons": {k: v for k, v in reason_rows},
            "brands": {k: v for k, v in brand_rows},
            "languages": {(k or "auto/null"): v for k, v in lang_rows},
            "resolutions": {k: v for k, v in res_rows},
            "cities": {k: v for k, v in city_rows},
        },
    }
