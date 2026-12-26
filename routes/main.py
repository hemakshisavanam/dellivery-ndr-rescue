from flask import Blueprint, abort, render_template, request
from flask_login import current_user, login_required
from sqlalchemy import or_

from extensions import db
from models import Shipment, NDREvent, Conversation, Resolution, Notification, AuditLog, AgentExecution, User, ShipmentAssignment, DeliveryAttempt
from services.analytics_service import get_dashboard_metrics
from services.agent_analytics import get_agent_control_center_data, get_system_health_metrics
from services.map_service import build_map_shipments, COORDINATE_SOURCE_LABEL
from services.assignment_service import get_agent_workloads

main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def index():
    metrics = get_dashboard_metrics()
    return render_template("index.html", metrics=metrics)


@main_bp.route("/dashboard")
@login_required
def dashboard():
    metrics = get_dashboard_metrics()
    recent_ndrs = NDREvent.query.order_by(NDREvent.attempted_at.desc()).limit(8).all()
    recent_notifs = Notification.query.order_by(Notification.created_at.desc()).limit(6).all()
    return render_template("dashboard.html", metrics=metrics, recent_ndrs=recent_ndrs, recent_notifs=recent_notifs)


@main_bp.route("/shipments")
@login_required
def shipments():
    q = (request.args.get("q") or "").strip()
    reason = (request.args.get("reason") or "").strip()
    status = (request.args.get("status") or "").strip()
    brand = (request.args.get("brand") or "").strip()
    language = (request.args.get("language") or "").strip()
    page = max(1, request.args.get("page", 1, type=int))
    per_page = 25

    query = Shipment.query
    # Delivery agents can ONLY see shipments actively assigned to them
    if current_user.role == "agent":
        assigned_ids = [
            r[0]
            for r in ShipmentAssignment.query.with_entities(ShipmentAssignment.shipment_id)
            .filter_by(agent_user_id=current_user.id, status="active")
            .all()
        ]
        query = query.filter(Shipment.id.in_(assigned_ids)) if assigned_ids else query.filter(Shipment.id == -1)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(Shipment.awb.ilike(like), Shipment.brand.ilike(like), Shipment.city.ilike(like), Shipment.customer_name.ilike(like)))
    if reason:
        query = query.filter(Shipment.ndr_reason == reason)
    if status:
        query = query.filter(Shipment.status == status)
    if brand:
        query = query.filter(Shipment.brand == brand)
    if language:
        if language == "null":
            query = query.filter(Shipment.preferred_language.is_(None))
        else:
            query = query.filter(Shipment.preferred_language == language)

    pagination = query.order_by(Shipment.id.asc()).paginate(page=page, per_page=per_page, error_out=False)

    brands = [b[0] for b in Shipment.query.with_entities(Shipment.brand).distinct().order_by(Shipment.brand).all()]
    reasons = [r[0] for r in Shipment.query.with_entities(Shipment.ndr_reason).distinct().order_by(Shipment.ndr_reason).all()]
    statuses = [s[0] for s in Shipment.query.with_entities(Shipment.status).distinct().order_by(Shipment.status).all()]

    return render_template(
        "shipments.html",
        pagination=pagination,
        brands=brands,
        reasons=reasons,
        statuses=statuses,
        filters={"q": q, "reason": reason, "status": status, "brand": brand, "language": language},
    )


@main_bp.route("/shipments/<awb>")
@login_required
def shipment_detail(awb: str):
    shipment = Shipment.query.filter_by(awb=awb).first()
    if not shipment:
        abort(404)
    # Enforce assigned-only access for delivery agents
    if current_user.role == "agent":
        is_assigned = ShipmentAssignment.query.filter_by(
            shipment_id=shipment.id, agent_user_id=current_user.id, status="active"
        ).first()
        if not is_assigned:
            abort(403)
    conversations = shipment.conversations.order_by(Conversation.started_at.desc()).all()
    resolutions = shipment.resolutions.order_by(Resolution.created_at.desc()).all()
    timeline = shipment.timeline_events.all()
    ndr_events = shipment.ndr_events.order_by(NDREvent.attempted_at.desc()).all()
    from services.shipment_lifecycle import get_allowed_next_statuses
    active_assignment = shipment.assignments.filter_by(status="active").first()
    delivery_attempts = shipment.delivery_attempts.order_by(DeliveryAttempt.attempted_at.desc()).all()
    agent_executions = (
        AgentExecution.query.filter_by(awb=shipment.awb)
        .order_by(AgentExecution.started_at.desc(), AgentExecution.id.desc())
        .limit(20)
        .all()
    )
    allowed_next_statuses = get_allowed_next_statuses(shipment.status)
    return render_template(
        "shipment_detail.html",
        shipment=shipment,
        conversations=conversations,
        resolutions=resolutions,
        timeline=timeline,
        ndr_events=ndr_events,
        active_assignment=active_assignment,
        delivery_attempts=delivery_attempts,
        agent_executions=agent_executions,
        allowed_next_statuses=allowed_next_statuses,
    )


@main_bp.route("/conversations")
@login_required
def conversations():
    status = (request.args.get("status") or "").strip()
    query = Conversation.query.filter(Conversation.is_eval.is_(False))
    if status:
        query = query.filter(Conversation.status == status)
    convs = query.order_by(Conversation.last_message_at.desc()).limit(100).all()
    active_id = request.args.get("id") or (convs[0].id if convs else None)
    active_conv = db.session.get(Conversation, active_id) if active_id else None
    active_agent_execs = (
        AgentExecution.query.filter_by(conversation_id=active_conv.id)
        .order_by(AgentExecution.started_at.desc(), AgentExecution.id.desc())
        .limit(12)
        .all()
        if active_conv
        else []
    )
    return render_template(
        "conversations.html",
        conversations=convs,
        active_conv=active_conv,
        active_agent_execs=active_agent_execs,
        status_filter=status,
    )


@main_bp.route("/operations")
@login_required
def operations():
    escalated = Conversation.query.filter(Conversation.is_eval.is_(False), Conversation.status == "escalated").order_by(Conversation.last_message_at.desc()).all()
    failed_writes = Resolution.query.filter(Resolution.tms_writeback_status == "failed").order_by(Resolution.updated_at.desc()).all()
    opt_outs = Shipment.query.filter(Shipment.is_opted_out.is_(True)).order_by(Shipment.updated_at.desc()).limit(50).all()
    audits = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(40).all()
    return render_template("operations.html", escalated=escalated, failed_writes=failed_writes, opt_outs=opt_outs, audits=audits)


@main_bp.route("/analytics")
@login_required
def analytics():
    metrics = get_dashboard_metrics()
    agent_data = get_agent_control_center_data()
    return render_template("analytics.html", metrics=metrics, agent_data=agent_data)


@main_bp.route("/agents")
@login_required
def agents():
    data = get_agent_control_center_data()
    recent_execs = AgentExecution.query.order_by(AgentExecution.started_at.desc(), AgentExecution.id.desc()).limit(30).all()
    health = get_system_health_metrics()
    return render_template("agents.html", data=data, recent_execs=recent_execs, health=health)


@main_bp.route("/agents/<agent_name>")
@login_required
def agent_detail(agent_name: str):
    from services.agents.registry import AGENT_MAP
    if agent_name not in AGENT_MAP:
        abort(404)
    meta = AGENT_MAP[agent_name]
    executions = (
        AgentExecution.query.filter_by(agent_name=agent_name)
        .order_by(AgentExecution.started_at.desc(), AgentExecution.id.desc())
        .limit(100)
        .all()
    )
    total = len(executions)
    failed = sum(1 for e in executions if e.status == "failed")
    avg_ms = round(sum(e.duration_ms for e in executions) / total, 2) if total else 0.0
    success_rate = round(((total - failed) / total) * 100, 1) if total else None
    return render_template(
        "agent_detail.html",
        agent=meta,
        executions=executions,
        stats={"total": total, "failed": failed, "avg_ms": avg_ms, "success_rate": success_rate},
    )


@main_bp.route("/workflow")
@login_required
def workflow():
    selected_awb = (request.args.get("awb") or "").strip()
    recent_awbs = [
        r[0]
        for r in db.session.query(AgentExecution.awb)
        .filter(AgentExecution.awb.isnot(None))
        .group_by(AgentExecution.awb)
        .order_by(db.func.max(AgentExecution.started_at).desc())
        .limit(20)
        .all()
    ]
    if not selected_awb and recent_awbs:
        selected_awb = recent_awbs[0]
    executions = (
        AgentExecution.query.filter_by(awb=selected_awb)
        .order_by(AgentExecution.started_at.asc(), AgentExecution.id.asc())
        .all()
        if selected_awb
        else []
    )
    shipment = Shipment.query.filter_by(awb=selected_awb).first() if selected_awb else None
    return render_template("workflow.html", selected_awb=selected_awb, recent_awbs=recent_awbs, executions=executions, shipment=shipment)


@main_bp.route("/logs")
@login_required
def logs():
    if not current_user.has_role("admin", "ops_lead"):
        abort(403)
    agent_filter = (request.args.get("agent") or "").strip()
    status_filter = (request.args.get("status") or "").strip()
    q = (request.args.get("q") or "").strip()

    query = AgentExecution.query
    if agent_filter:
        query = query.filter_by(agent_name=agent_filter)
    if status_filter:
        query = query.filter_by(status=status_filter)
    if q:
        query = query.filter(AgentExecution.awb.ilike(f"%{q}%") | AgentExecution.task_description.ilike(f"%{q}%"))
    executions = query.order_by(AgentExecution.started_at.desc(), AgentExecution.id.desc()).limit(100).all()
    audits = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(40).all()
    return render_template(
        "logs.html",
        executions=executions,
        audits=audits,
        filters={"agent": agent_filter, "status": status_filter, "q": q},
    )


@main_bp.route("/settings")
@login_required
def settings():
    if not current_user.has_role("admin"):
        abort(403)
    health = get_system_health_metrics()
    return render_template("settings.html", health=health)


@main_bp.route("/map")
@login_required
def live_map():
    status = (request.args.get("status") or "").strip()
    city = (request.args.get("city") or "").strip()
    brand = (request.args.get("brand") or "").strip()
    q = (request.args.get("q") or "").strip()
    selected_agent_id = None
    if current_user.role == "agent":
        selected_agent_id = current_user.id
    elif request.args.get("agent_id"):
        try:
            selected_agent_id = int(request.args.get("agent_id"))
        except (ValueError, TypeError):
            selected_agent_id = None

    brands = [b[0] for b in Shipment.query.with_entities(Shipment.brand).distinct().order_by(Shipment.brand).all()]
    cities = [c[0] for c in Shipment.query.with_entities(Shipment.city).distinct().order_by(Shipment.city).all()]
    statuses = [s[0] for s in Shipment.query.with_entities(Shipment.status).distinct().order_by(Shipment.status).all()]
    agents_list = User.query.filter_by(role="agent").order_by(User.name.asc()).all()
    map_data = build_map_shipments(
        status=status, city=city, brand=brand, q=q, agent_user_id=selected_agent_id, limit=250
    )
    return render_template(
        "map.html",
        map_data=map_data,
        brands=brands,
        cities=cities,
        statuses=statuses,
        agents_list=agents_list,
        filters={"status": status, "city": city, "brand": brand, "q": q, "agent_id": selected_agent_id},
        coordinate_source=COORDINATE_SOURCE_LABEL,
    )


@main_bp.route("/admin")
@login_required
def admin_control():
    from flask_login import current_user
    if not current_user.has_role("admin", "ops_lead"):
        abort(403)
    users = User.query.order_by(User.created_at.asc()).all()
    metrics = get_dashboard_metrics()
    agent_data = get_agent_control_center_data()
    health = get_system_health_metrics()
    recent_audits = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(25).all()
    return render_template(
        "admin.html",
        users=users,
        metrics=metrics,
        agent_data=agent_data,
        health=health,
        recent_audits=recent_audits,
    )


@main_bp.route("/my-deliveries")
@login_required
def my_deliveries():
    from flask_login import current_user
    from services.assignment_service import get_optimized_agent_route
    assignments = (
        ShipmentAssignment.query.filter_by(agent_user_id=current_user.id)
        .order_by(ShipmentAssignment.status.asc(), ShipmentAssignment.assigned_at.desc())
        .all()
    )
    active_count = sum(1 for a in assignments if a.status == "active")
    completed_count = sum(1 for a in assignments if a.status == "completed")
    route_order = get_optimized_agent_route(current_user.id) if active_count else []
    attempts = (
        DeliveryAttempt.query.filter_by(agent_user_id=current_user.id)
        .order_by(DeliveryAttempt.attempted_at.desc())
        .limit(20)
        .all()
    )
    return render_template(
        "my_deliveries.html",
        assignments=assignments,
        active_count=active_count,
        completed_count=completed_count,
        route_order=route_order,
        attempts=attempts,
    )


@main_bp.route("/assignments")
@login_required
def assignments_page():
    from flask_login import current_user
    if not current_user.has_role("admin", "ops_lead"):
        abort(403)
    workloads = get_agent_workloads()
    active_assignments = (
        ShipmentAssignment.query.filter_by(status="active")
        .order_by(ShipmentAssignment.assigned_at.desc())
        .limit(100)
        .all()
    )
    unassigned = (
        Shipment.query.filter(Shipment.status.in_(("ndr_open", "reattempt_scheduled", "address_updated")))
        .order_by(Shipment.id.asc())
        .limit(50)
        .all()
    )
    return render_template(
        "assignments.html",
        workloads=workloads,
        active_assignments=active_assignments,
        unassigned=unassigned,
    )


@main_bp.route("/workforce")
@login_required
def workforce():
    if not current_user.has_role("admin", "ops_lead"):
        abort(403)
    from services.assignment_service import get_workforce_performance
    perf = get_workforce_performance()
    active_agents = sum(1 for p in perf if p["is_active"])
    total_pending = sum(p["pending_workload"] for p in perf)
    total_delivered = sum(p["successful_deliveries"] for p in perf)
    return render_template(
        "workforce.html",
        perf=perf,
        summary={
            "total_agents": len(perf),
            "active_agents": active_agents,
            "inactive_agents": len(perf) - active_agents,
            "total_pending": total_pending,
            "total_delivered": total_delivered,
        },
    )


@main_bp.route("/workforce/<int:user_id>")
@login_required
def workforce_profile(user_id: int):
    # Delivery agents can only view their own profile
    if not current_user.has_role("admin", "ops_lead") and current_user.id != user_id:
        abort(403)
    agent = db.session.get(User, user_id)
    if not agent:
        abort(404)
    from services.assignment_service import get_workforce_performance
    stats = next((p for p in get_workforce_performance() if p["id"] == user_id), None)
    assignments = ShipmentAssignment.query.filter_by(agent_user_id=user_id).order_by(ShipmentAssignment.assigned_at.desc()).limit(50).all()
    attempts = DeliveryAttempt.query.filter_by(agent_user_id=user_id).order_by(DeliveryAttempt.attempted_at.desc()).limit(50).all()
    return render_template("workforce_profile.html", agent=agent, stats=stats, assignments=assignments, attempts=attempts)


@main_bp.route("/notifications")
@login_required
def notifications():
    category = (request.args.get("category") or "").strip()
    unread_only = request.args.get("unread") == "1"
    query = Notification.query
    if category:
        query = query.filter_by(category=category)
    if unread_only:
        query = query.filter_by(is_read=False)
    items = query.order_by(Notification.created_at.desc()).limit(100).all()
    unread_count = Notification.query.filter_by(is_read=False).count()
    categories = [c[0] for c in Notification.query.with_entities(Notification.category).distinct().order_by(Notification.category).all()]
    return render_template(
        "notifications.html",
        items=items,
        unread_count=unread_count,
        categories=categories,
        filters={"category": category, "unread": unread_only},
    )


@main_bp.route("/jobs")
@login_required
def jobs_page():
    if not current_user.has_role("admin", "ops_lead"):
        abort(403)
    from models import BackgroundJobRun
    from services.automation_service import compute_sla_summary
    sla = compute_sla_summary()
    runs = BackgroundJobRun.query.order_by(BackgroundJobRun.started_at.desc(), BackgroundJobRun.id.desc()).limit(50).all()
    return render_template("jobs.html", sla=sla, runs=runs)
