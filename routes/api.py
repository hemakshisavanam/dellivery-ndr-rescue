import csv
import io
import logging
from datetime import datetime, timezone

from flask import Blueprint, Response, current_app, jsonify, request
from flask_login import current_user, login_required

from extensions import csrf, db
from models import AuditLog, Conversation, Message, Notification, Resolution, Shipment, AgentExecution, User
from services.analytics_service import get_dashboard_metrics
from services.agent_analytics import get_agent_control_center_data, get_system_health_metrics
from services.map_service import build_map_shipments
from services.assignment_service import assign_shipment, get_agent_workloads, record_delivery_attempt
from services.conversation_service import process_customer_message, send_single_reminder, start_conversation
from services.ndr_service import upsert_ndr_record
from services.tms_client import TMSClient, TMSError
from services.writeback_service import add_timeline_event, execute_writeback

logger = logging.getLogger(__name__)
api_bp = Blueprint("api", __name__, url_prefix="/api")


# =========================================================================
# AUTOMATED EVALUATION HOOKS (EXACT CONTRACT - DO NOT ALTER PATHS/SHAPES)
# =========================================================================

@api_bp.route("/eval/conversations", methods=["POST"])
@csrf.exempt
def eval_create_conversation():
    """
    Request:  {"awb": "SHIPMENT_AWB", "tms_api_key": "TMS_API_KEY"}
    Response: {"conversation_id": "...", "messages": [{"text": "..."}]}
    """
    data = request.get_json(silent=True) or {}
    awb = (data.get("awb") or "").strip()
    tms_api_key = (data.get("tms_api_key") or "").strip()

    if not awb:
        return jsonify({"error": "Missing required field: awb"}), 400

    client = TMSClient(api_key=tms_api_key or None)
    shipment = Shipment.query.filter_by(awb=awb).first()

    # Fetch live shipment context from TMS when a key is supplied
    if tms_api_key and not current_app.config.get("TMS_MOCK_MODE"):
        try:
            remote = client.get_shipment(awb)
            ndr_data = client.get_ndr_page(status="open", page=1, per_page=5, awb=awb)
            items = ndr_data.get("items") or ndr_data.get("data") or []
            record = items[0] if items else remote
            if isinstance(record, dict) and record.get("awb"):
                shipment, _, _ = upsert_ndr_record(record, source="eval", commit=True)
        except TMSError as exc:
            logger.warning("Eval TMS fetch failed for %s: %s", awb, exc)
            if not shipment:
                return jsonify({"error": "Unable to retrieve shipment from TMS"}), 502

    if not shipment:
        # Check if shipment exists in mock mode
        if current_app.config.get("TMS_MOCK_MODE"):
            remote = client.get_shipment(awb)
            shipment, _, _ = upsert_ndr_record(
                {
                    "ndr_id": f"NDR-{awb}",
                    "awb": awb,
                    "brand": remote.get("brand", "DemoBrand"),
                    "reason_code": remote.get("reason_code", "CUSTOMER_NOT_REACHABLE"),
                    "courier_remark": remote.get("courier_remark", "Customer unreachable"),
                    "attempt_no": 1,
                    "payment_mode": remote.get("payment_mode", "COD"),
                    "cod_amount": remote.get("cod_amount", 499),
                    "customer": remote.get("customer", {"name": "Customer", "phone": "9000000000", "preferred_language": "en"}),
                    "address": remote.get("address", {"line1": "Unknown", "city": "Mumbai", "pincode": "400001"}),
                    "items": remote.get("items", []),
                },
                source="eval",
                commit=True,
            )
        else:
            return jsonify({"error": "Shipment not found"}), 404

    conv, opening_msg = start_conversation(
        shipment,
        language=shipment.preferred_language or "en",
        is_eval=True,
        tms_api_key=tms_api_key or None,
    )
    return jsonify({
        "conversation_id": conv.id,
        "messages": [{"text": opening_msg.text}],
    }), 201


@api_bp.route("/eval/conversations/<conversation_id>/messages", methods=["POST"])
@csrf.exempt
def eval_send_message(conversation_id: str):
    """
    Request:  {"text": "Customer message"}
    Response: {"messages": [{"text": "Agent response"}]}
    """
    conv = db.session.get(Conversation, conversation_id)
    if not conv:
        return jsonify({"error": "Conversation not found"}), 404

    data = request.get_json(silent=True) or {}
    text = data.get("text")
    if text is None:
        return jsonify({"error": "Missing required field: text"}), 400

    client = TMSClient(api_key=conv.tms_api_key_ref or None)
    replies = process_customer_message(conv, str(text), tms_client=client)
    return jsonify({
        "messages": [{"text": m.text} for m in replies],
    }), 200


# =========================================================================
# INTERNAL OPERATIONS & CHAT APIS
# =========================================================================

@api_bp.route("/metrics", methods=["GET"])
@login_required
def api_metrics():
    return jsonify(get_dashboard_metrics())


@api_bp.route("/shipments", methods=["GET"])
@login_required
def api_shipments():
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, request.args.get("per_page", 25, type=int))
    q = (request.args.get("q") or "").strip()
    query = Shipment.query
    if current_user.role == "agent":
        from models import ShipmentAssignment
        assigned_ids = [
            r[0]
            for r in ShipmentAssignment.query.with_entities(ShipmentAssignment.shipment_id)
            .filter_by(agent_user_id=current_user.id, status="active")
            .all()
        ]
        query = query.filter(Shipment.id.in_(assigned_ids)) if assigned_ids else query.filter(Shipment.id == -1)
    if q:
        like = f"%{q}%"
        query = query.filter(Shipment.awb.ilike(like) | Shipment.brand.ilike(like))
    pag = query.order_by(Shipment.id.asc()).paginate(page=page, per_page=per_page, error_out=False)
    return jsonify({
        "items": [s.to_dict() for s in pag.items],
        "page": pag.page,
        "pages": pag.pages,
        "total": pag.total,
    })


@api_bp.route("/shipments/<awb>/transition", methods=["POST"])
@login_required
def api_transition_shipment(awb: str):
    if not current_user.has_role("admin", "ops_lead"):
        return jsonify({"error": "Admin or Operations Manager role required"}), 403
    from services.shipment_lifecycle import (
        InvalidTransitionError,
        get_allowed_next_statuses,
        transition_shipment_status,
    )
    shipment = Shipment.query.filter_by(awb=awb).first_or_404()
    data = request.get_json(silent=True) or {}
    new_status = (data.get("status") or "").strip().lower()
    reason = (data.get("reason") or f"Updated by {current_user.name}").strip()[:240]
    try:
        evt = transition_shipment_status(
            shipment,
            new_status,
            actor="human",
            user_id=current_user.id,
            reason=reason,
            commit=True,
        )
        return jsonify({
            "shipment": shipment.to_dict(),
            "event": evt.to_dict(),
            "allowed_next_statuses": get_allowed_next_statuses(shipment.status),
        }), 200
    except InvalidTransitionError as exc:
        return jsonify({"error": str(exc)}), 400


@api_bp.route("/shipments/<awb>/start-chat", methods=["POST"])
@login_required
def api_start_chat(awb: str):
    if current_user.role in ("evaluator", "viewer"):
        return jsonify({"error": "Demo/Viewer accounts cannot initiate live outreach"}), 403
    shipment = Shipment.query.filter_by(awb=awb).first_or_404()
    conv, msg = start_conversation(shipment, language=shipment.preferred_language or "en", is_eval=False)
    db.session.add(AuditLog(user_id=current_user.id, action="start_conversation", entity_type="conversation", entity_id=conv.id, details_masked=awb))
    db.session.commit()
    return jsonify({"conversation": conv.to_dict(), "opening_message": msg.to_dict()}), 201


@api_bp.route("/conversations/<conversation_id>", methods=["GET"])
@login_required
def api_get_conversation(conversation_id: str):
    conv = Conversation.query.get_or_404(conversation_id)
    return jsonify({
        "conversation": conv.to_dict(include_messages=True),
        "shipment": conv.shipment.to_dict(include_details=True),
    })


@api_bp.route("/conversations/<conversation_id>/customer-reply", methods=["POST"])
@login_required
def api_customer_reply(conversation_id: str):
    if current_user.role in ("evaluator", "viewer"):
        return jsonify({"error": "Demo/Viewer accounts cannot modify live conversations"}), 403
    conv = db.session.get(Conversation, conversation_id)
    if not conv:
        return jsonify({"error": "Conversation not found"}), 404
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Message text is required"}), 400
    replies = process_customer_message(conv, text)
    return jsonify({
        "conversation": conv.to_dict(include_messages=True),
        "shipment": conv.shipment.to_dict(include_details=True),
        "replies": [r.to_dict() for r in replies],
    })


@api_bp.route("/conversations/<conversation_id>/takeover", methods=["POST"])
@login_required
def api_takeover(conversation_id: str):
    if current_user.role in ("evaluator", "viewer"):
        return jsonify({"error": "Demo/Viewer accounts cannot take over live conversations"}), 403
    conv = Conversation.query.get_or_404(conversation_id)
    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "Manual ops intervention").strip()[:250]
    conv.handler_mode = "human"
    conv.assigned_user_id = current_user.id
    conv.takeover_reason = reason
    add_timeline_event(conv.shipment, "human_takeover", "Human Takeover Activated", f"Agent {current_user.name} took over: {reason}", actor="human", status="warning")
    db.session.add(AuditLog(user_id=current_user.id, action="human_takeover", entity_type="conversation", entity_id=conv.id, details_masked=reason))
    db.session.commit()
    return jsonify({"conversation": conv.to_dict()})


@api_bp.route("/conversations/<conversation_id>/resume-ai", methods=["POST"])
@login_required
def api_resume_ai(conversation_id: str):
    if current_user.role in ("evaluator", "viewer"):
        return jsonify({"error": "Demo/Viewer accounts cannot modify conversation automation"}), 403
    conv = Conversation.query.get_or_404(conversation_id)
    if conv.is_opted_out or conv.shipment.is_opted_out:
        return jsonify({"error": "Cannot resume automation for an opted-out customer."}), 409
    conv.handler_mode = "ai"
    conv.takeover_reason = None
    add_timeline_event(conv.shipment, "ai_resumed", "AI Automation Resumed", f"Resumed by {current_user.name}.", actor="human", status="info")
    db.session.commit()
    return jsonify({"conversation": conv.to_dict()})


@api_bp.route("/conversations/<conversation_id>/human-message", methods=["POST"])
@login_required
def api_human_message(conversation_id: str):
    if current_user.role in ("evaluator", "viewer"):
        return jsonify({"error": "Demo/Viewer accounts cannot send live customer messages"}), 403
    conv = Conversation.query.get_or_404(conversation_id)
    if conv.is_opted_out or conv.shipment.is_opted_out:
        return jsonify({"error": "Customer opted out (STOP). Messaging blocked."}), 403
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Message text is required"}), 400
    conv.handler_mode = "human"
    conv.assigned_user_id = current_user.id
    msg = Message(conversation_id=conv.id, sender="human", text=text, language=conv.language, intent="human_agent", engine="human")
    db.session.add(msg)
    conv.last_message_at = datetime.now(timezone.utc)
    db.session.commit()
    return jsonify({"message": msg.to_dict(), "conversation": conv.to_dict(include_messages=True)})


@api_bp.route("/conversations/<conversation_id>/remind", methods=["POST"])
@login_required
def api_remind(conversation_id: str):
    if current_user.role in ("evaluator", "viewer"):
        return jsonify({"error": "Demo/Viewer accounts cannot trigger reminders"}), 403
    conv = Conversation.query.get_or_404(conversation_id)
    result = send_single_reminder(conv)
    return jsonify(result)


@api_bp.route("/resolutions/<int:resolution_id>/retry", methods=["POST"])
@login_required
def api_retry_resolution(resolution_id: int):
    if not current_user.has_role("admin", "ops_lead"):
        return jsonify({"error": "Admin or Operations Manager role required"}), 403
    res = Resolution.query.get_or_404(resolution_id)
    updated = execute_writeback(
        res.shipment, res.conversation_id, res.resolution_type, res.payload,
        customer_confirmed=res.customer_confirmed, idempotency_key=res.idempotency_key,
    )
    return jsonify({"resolution": updated.to_dict()})


@api_bp.route("/tms/poll", methods=["POST"])
@login_required
def api_tms_poll():
    if not current_user.has_role("admin", "ops_lead"):
        return jsonify({"error": "Insufficient role"}), 403
    client = TMSClient()
    try:
        events = client.fetch_all_ndrs(status="open", max_pages=2)
        imported = 0
        for rec in events:
            if isinstance(rec, dict) and rec.get("awb"):
                _, _, is_new = upsert_ndr_record(rec, source="tms_poll", commit=False)
                if is_new:
                    imported += 1
        db.session.commit()
        return jsonify({"ok": True, "fetched": len(events), "imported": imported})
    except TMSError as exc:
        return jsonify({"error": str(exc)}), 502


@api_bp.route("/notifications/read-all", methods=["POST"])
@login_required
def api_read_all_notifications():
    Notification.query.filter_by(is_read=False).update({"is_read": True})
    db.session.commit()
    return jsonify({"ok": True})


@api_bp.route("/notifications", methods=["GET"])
@login_required
def api_list_notifications():
    category = (request.args.get("category") or "").strip()
    unread_only = request.args.get("unread") == "1"
    limit = min(200, request.args.get("limit", 50, type=int))
    query = Notification.query
    if category:
        query = query.filter_by(category=category)
    if unread_only:
        query = query.filter_by(is_read=False)
    rows = query.order_by(Notification.created_at.desc()).limit(limit).all()
    return jsonify({
        "items": [n.to_dict() for n in rows],
        "unread_count": Notification.query.filter_by(is_read=False).count(),
    })


@api_bp.route("/notifications/<int:notif_id>/read", methods=["POST"])
@login_required
def api_mark_notification_read(notif_id: int):
    notif = db.session.get(Notification, notif_id)
    if not notif:
        return jsonify({"error": "Notification not found"}), 404
    notif.is_read = True
    db.session.commit()
    return jsonify({"notification": notif.to_dict()})


@api_bp.route("/sla/summary", methods=["GET"])
@login_required
def api_sla_summary():
    from services.automation_service import compute_sla_summary
    return jsonify(compute_sla_summary())


@api_bp.route("/jobs/history", methods=["GET"])
@login_required
def api_jobs_history():
    if not current_user.has_role("admin", "ops_lead"):
        return jsonify({"error": "Admin or Operations Manager role required"}), 403
    from models import BackgroundJobRun
    rows = BackgroundJobRun.query.order_by(BackgroundJobRun.started_at.desc(), BackgroundJobRun.id.desc()).limit(50).all()
    return jsonify({"items": [r.to_dict() for r in rows]})


@api_bp.route("/jobs/run", methods=["POST"])
@login_required
def api_jobs_run():
    if not current_user.has_role("admin", "ops_lead"):
        return jsonify({"error": "Admin or Operations Manager role required"}), 403
    from services.automation_service import (
        run_reminder_sweep,
        run_retry_failed_writebacks,
        run_sla_monitor,
        run_tms_poll_job,
    )
    data = request.get_json(silent=True) or {}
    job_type = (data.get("job_type") or "").strip().lower()
    actor = current_user.email

    if job_type == "sla_monitor":
        run = run_sla_monitor(triggered_by=actor)
    elif job_type == "retry_writebacks":
        run = run_retry_failed_writebacks(triggered_by=actor)
    elif job_type == "reminder_sweep":
        run = run_reminder_sweep(triggered_by=actor)
    elif job_type == "tms_poll":
        run = run_tms_poll_job(triggered_by=actor)
    else:
        return jsonify({"error": "Unknown job_type. Allowed: sla_monitor, retry_writebacks, reminder_sweep, tms_poll"}), 400
    return jsonify({"job": run.to_dict()}), 201


@api_bp.route("/health", methods=["GET"])
def api_health():
    return jsonify({"status": "ok", "service": "dellivery-ndr-rescue"})


@api_bp.route("/agents/status", methods=["GET"])
@login_required
def api_agents_status():
    return jsonify(get_agent_control_center_data())


@api_bp.route("/agents/executions", methods=["GET"])
@login_required
def api_agents_executions():
    agent_name = (request.args.get("agent") or "").strip()
    status = (request.args.get("status") or "").strip()
    awb = (request.args.get("awb") or "").strip()
    limit = min(200, request.args.get("limit", 50, type=int))

    query = AgentExecution.query
    if agent_name:
        query = query.filter_by(agent_name=agent_name)
    if status:
        query = query.filter_by(status=status)
    if awb:
        query = query.filter_by(awb=awb)
    rows = query.order_by(AgentExecution.started_at.desc(), AgentExecution.id.desc()).limit(limit).all()
    return jsonify({"items": [r.to_dict() for r in rows]})


@api_bp.route("/agents/workflow/<awb>", methods=["GET"])
@login_required
def api_agents_workflow(awb: str):
    rows = (
        AgentExecution.query.filter_by(awb=awb)
        .order_by(AgentExecution.started_at.asc(), AgentExecution.id.asc())
        .all()
    )
    return jsonify({"awb": awb, "executions": [r.to_dict() for r in rows]})


@api_bp.route("/system/health", methods=["GET"])
@login_required
def api_system_health():
    return jsonify(get_system_health_metrics())


@api_bp.route("/map/shipments", methods=["GET"])
@login_required
def api_map_shipments():
    # Delivery agents can only see their own actively assigned shipments
    agent_id = None
    if current_user.role == "agent":
        agent_id = current_user.id
    elif request.args.get("agent_id"):
        try:
            agent_id = int(request.args.get("agent_id"))
        except (ValueError, TypeError):
            return jsonify({"error": "Invalid agent_id"}), 400
    return jsonify(
        build_map_shipments(
            status=(request.args.get("status") or "").strip(),
            city=(request.args.get("city") or "").strip(),
            brand=(request.args.get("brand") or "").strip(),
            q=(request.args.get("q") or "").strip(),
            agent_user_id=agent_id,
            limit=min(500, request.args.get("limit", 250, type=int)),
        )
    )


@api_bp.route("/map/route/<int:agent_user_id>", methods=["GET"])
@login_required
def api_map_agent_route(agent_user_id: int):
    if not current_user.has_role("admin", "ops_lead") and current_user.id != agent_user_id:
        return jsonify({"error": "Not authorized to view this agent's route"}), 403
    from services.map_service import build_agent_route_plan
    plan = build_agent_route_plan(agent_user_id)
    if plan.get("error"):
        return jsonify(plan), 404
    return jsonify(plan)


@api_bp.route("/admin/users", methods=["POST"])
@login_required
def api_admin_create_user():
    """Super Admin only: create privileged or standard user accounts."""
    if not current_user.has_role("admin"):
        return jsonify({"error": "Super Admin role required"}), 403
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    role = (data.get("role") or "agent").strip().lower()

    if not name or not email or "@" not in email:
        return jsonify({"error": "Valid name and email are required"}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters"}), 400
    if role not in ("admin", "ops_lead", "agent", "viewer"):
        return jsonify({"error": "Invalid role"}), 400
    if User.query.filter_by(email=email).first():
        return jsonify({"error": "An account with that email already exists"}), 409

    user = User(name=name, email=email, role=role, is_active_user=True)
    user.set_password(password)
    db.session.add(user)
    db.session.add(
        AuditLog(
            user_id=current_user.id,
            action="admin_create_user",
            entity_type="user",
            entity_id=email,
            details_masked=f"role={role}",
            ip_address=request.remote_addr,
        )
    )
    db.session.commit()
    return jsonify({"user": user.to_dict()}), 201


@api_bp.route("/admin/users/<int:user_id>/role", methods=["POST"])
@login_required
def api_admin_update_role(user_id: int):
    if not current_user.has_role("admin"):
        return jsonify({"error": "Super Admin role required"}), 403
    user = db.session.get(User, user_id)
    if not user:
        return jsonify({"error": "User not found"}), 404
    data = request.get_json(silent=True) or {}
    new_role = (data.get("role") or "").strip().lower()
    if new_role not in ("admin", "ops_lead", "agent", "viewer"):
        return jsonify({"error": "Invalid role"}), 400
    old_role = user.role
    user.role = new_role
    db.session.add(
        AuditLog(
            user_id=current_user.id,
            action="role_updated",
            entity_type="user",
            entity_id=str(user.id),
            details_masked=f"{old_role} -> {new_role}",
            ip_address=request.remote_addr,
        )
    )
    db.session.commit()
    return jsonify({"user": user.to_dict()})


@api_bp.route("/admin/users/<int:user_id>/toggle", methods=["POST"])
@login_required
def api_admin_toggle_user(user_id: int):
    if not current_user.has_role("admin"):
        return jsonify({"error": "Super Admin role required"}), 403
    if user_id == current_user.id:
        return jsonify({"error": "Cannot deactivate your own account"}), 400
    user = db.session.get(User, user_id)
    if not user:
        return jsonify({"error": "User not found"}), 404
    user.is_active_user = not user.is_active_user
    db.session.add(
        AuditLog(
            user_id=current_user.id,
            action="user_status_toggled",
            entity_type="user",
            entity_id=str(user.id),
            details_masked=f"active={user.is_active_user}",
            ip_address=request.remote_addr,
        )
    )
    db.session.commit()
    return jsonify({"user": user.to_dict()})


@api_bp.route("/admin/import-dataset", methods=["POST"])
@login_required
def api_admin_import_dataset():
    """Super Admin only: idempotently import the official 2,000 NDR events without needing Render Shell."""
    if not current_user.has_role("admin"):
        return jsonify({"error": "Super Admin role required"}), 403
    import os
    from services.ndr_service import import_ndr_jsonl
    ndr_path = current_app.config.get("NDR_DATASET_PATH", "")
    if not ndr_path or not os.path.exists(ndr_path):
        return jsonify({"error": "Official dataset file not found on server"}), 404
    stats = import_ndr_jsonl(ndr_path, source="dataset")
    seeded = 0
    if Conversation.query.filter_by(is_eval=False).count() == 0:
        for s in Shipment.query.order_by(Shipment.id.asc()).limit(10).all():
            start_conversation(s, language=s.preferred_language or "en", is_eval=False)
            seeded += 1
    db.session.add(
        AuditLog(
            user_id=current_user.id,
            action="admin_import_dataset",
            entity_type="dataset",
            entity_id="ndr_events.jsonl",
            details_masked=f"imported={stats['imported']} skipped={stats['skipped']} seeded_chats={seeded}",
            ip_address=request.remote_addr,
        )
    )
    db.session.commit()
    return jsonify({"ok": True, **stats, "seeded_conversations": seeded})


# =========================================================================
# DELIVERY AGENT ASSIGNMENT, FIELD ATTEMPTS & CSV EXPORTS
# =========================================================================

@api_bp.route("/assignments", methods=["GET"])
@login_required
def api_list_assignments():
    from models import ShipmentAssignment
    if current_user.has_role("admin", "ops_lead"):
        rows = ShipmentAssignment.query.order_by(ShipmentAssignment.assigned_at.desc()).limit(200).all()
    else:
        rows = ShipmentAssignment.query.filter_by(agent_user_id=current_user.id).order_by(ShipmentAssignment.assigned_at.desc()).limit(100).all()
    return jsonify({"items": [r.to_dict() for r in rows], "workloads": get_agent_workloads()})


@api_bp.route("/workforce/performance", methods=["GET"])
@login_required
def api_workforce_performance():
    if not current_user.has_role("admin", "ops_lead"):
        return jsonify({"error": "Admin or Operations Manager role required"}), 403
    from services.assignment_service import get_workforce_performance
    return jsonify({"agents": get_workforce_performance()})


@api_bp.route("/shipments/<awb>/assign", methods=["POST"])
@login_required
def api_assign_shipment(awb: str):
    if not current_user.has_role("admin", "ops_lead"):
        return jsonify({"error": "Admin or Operations Manager role required"}), 403
    shipment = Shipment.query.filter_by(awb=awb).first_or_404()
    data = request.get_json(silent=True) or {}
    agent_id = data.get("agent_user_id")
    if agent_id is not None and agent_id != "":
        try:
            agent_id = int(agent_id)
        except (ValueError, TypeError):
            return jsonify({"error": "Invalid agent_user_id"}), 400
    else:
        agent_id = None
    try:
        assignment = assign_shipment(
            shipment,
            agent_id,
            assigned_by_user_id=current_user.id,
            notes=str(data.get("notes") or ""),
        )
        return jsonify({"assignment": assignment.to_dict(), "shipment": shipment.to_dict()}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@api_bp.route("/shipments/<awb>/delivery-attempt", methods=["POST"])
@login_required
def api_delivery_attempt(awb: str):
    if current_user.role in ("evaluator", "viewer"):
        return jsonify({"error": "Demo/Viewer accounts cannot submit delivery attempts"}), 403
    from models import ShipmentAssignment
    shipment = Shipment.query.filter_by(awb=awb).first_or_404()
    # Delivery agents can only update shipments actively assigned to them
    if not current_user.has_role("admin", "ops_lead"):
        assigned = ShipmentAssignment.query.filter_by(
            shipment_id=shipment.id, agent_user_id=current_user.id, status="active"
        ).first()
        if not assigned:
            return jsonify({"error": "Not assigned to this shipment"}), 403
    data = request.get_json(silent=True) or {}
    try:
        attempt = record_delivery_attempt(
            shipment,
            current_user,
            data.get("outcome", ""),
            failure_reason=str(data.get("failure_reason") or ""),
            remarks=str(data.get("remarks") or ""),
            pod_reference=str(data.get("pod_reference") or ""),
        )
        return jsonify({"attempt": attempt.to_dict(), "shipment": shipment.to_dict()}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@api_bp.route("/exports/shipments.csv", methods=["GET"])
@login_required
def api_export_shipments_csv():
    if not current_user.has_role("admin", "ops_lead"):
        return jsonify({"error": "Admin or Operations Manager role required"}), 403
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["awb", "brand", "status", "ndr_reason", "attempt_no", "city", "pincode", "payment_mode", "cod_amount", "preferred_language", "is_opted_out"])
    for s in Shipment.query.order_by(Shipment.id.asc()).all():
        writer.writerow([s.awb, s.brand, s.status, s.ndr_reason, s.attempt_no, s.city, s.pincode, s.payment_mode, s.cod_amount, s.preferred_language or "", s.is_opted_out])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=dellivery_shipments_export.csv"},
    )


@api_bp.route("/exports/agent-logs.csv", methods=["GET"])
@login_required
def api_export_agent_logs_csv():
    if not current_user.has_role("admin", "ops_lead"):
        return jsonify({"error": "Admin or Operations Manager role required"}), 403
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["execution_id", "agent_name", "awb", "status", "duration_ms", "next_agent", "task_description", "started_at"])
    for ex in AgentExecution.query.order_by(AgentExecution.started_at.desc()).limit(1000).all():
        writer.writerow([
            ex.execution_id, ex.agent_name, ex.awb or "", ex.status,
            round(ex.duration_ms, 2), ex.next_agent or "", ex.task_description,
            ex.started_at.isoformat() if ex.started_at else "",
        ])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=dellivery_agent_logs_export.csv"},
    )
