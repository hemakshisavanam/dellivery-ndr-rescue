import logging
from flask import current_app
from sqlalchemy import func

from extensions import db
from models import AgentExecution, Conversation, Resolution, Shipment
from services.agents.registry import AGENT_CATALOG

logger = logging.getLogger(__name__)


def get_agent_control_center_data() -> dict:
    """Real database-backed stats for all 12 specialized agents."""
    rows = (
        db.session.query(
            AgentExecution.agent_name,
            func.count(AgentExecution.id),
            func.avg(AgentExecution.duration_ms),
        )
        .group_by(AgentExecution.agent_name)
        .all()
    )
    totals = {r[0]: int(r[1]) for r in rows}
    avg_ms = {r[0]: round(float(r[2] or 0.0), 2) for r in rows}

    status_rows = (
        db.session.query(AgentExecution.agent_name, AgentExecution.status, func.count(AgentExecution.id))
        .group_by(AgentExecution.agent_name, AgentExecution.status)
        .all()
    )
    by_status: dict[str, dict[str, int]] = {}
    for name, status, cnt in status_rows:
        by_status.setdefault(name, {})[status] = int(cnt)

    cards = []
    active_count = 0
    total_executions = 0
    total_failures = 0

    for meta in AGENT_CATALOG:
        name = meta["name"]
        count = totals.get(name, 0)
        st_map = by_status.get(name, {})
        failed = st_map.get("failed", 0)
        blocked = st_map.get("blocked", 0)
        escalated = st_map.get("escalated", 0)
        success_like = count - failed
        success_rate = round((success_like / count) * 100, 1) if count > 0 else None

        last_exec = (
            AgentExecution.query.filter_by(agent_name=name)
            .order_by(AgentExecution.started_at.desc(), AgentExecution.id.desc())
            .first()
        )
        if last_exec:
            current_status = last_exec.status if last_exec.status in ("running", "failed", "waiting", "escalated", "blocked") else "active"
            active_count += 1
        else:
            current_status = "idle"

        total_executions += count
        total_failures += failed

        cards.append({
            **meta,
            "current_status": current_status,
            "total_runs": count,
            "failed_count": failed,
            "blocked_count": blocked,
            "escalated_count": escalated,
            "avg_duration_ms": avg_ms.get(name, 0.0),
            "success_rate": success_rate,
            "last_awb": last_exec.awb if last_exec else None,
            "last_task": last_exec.task_description if last_exec else "Awaiting trigger",
            "last_run_at": last_exec.started_at.isoformat() if last_exec else None,
            "last_duration_ms": round(last_exec.duration_ms, 2) if last_exec else 0.0,
        })

    return {
        "summary": {
            "total_agents": len(AGENT_CATALOG),
            "active_agents": active_count,
            "idle_agents": len(AGENT_CATALOG) - active_count,
            "total_executions": total_executions,
            "failed_executions": total_failures,
            "overall_success_rate": round(((total_executions - total_failures) / total_executions) * 100, 1) if total_executions else None,
        },
        "agents": cards,
    }


def get_system_health_metrics() -> dict:
    """Real measurements only — report 'Not configured' when unavailable."""
    cpu_pct = "Not configured"
    mem_pct = "Not configured"
    try:
        import psutil
        cpu_pct = f"{psutil.cpu_percent(interval=0.05)}%"
        mem_pct = f"{psutil.virtual_memory().percent}%"
    except Exception as exc:
        logger.debug("psutil unavailable for system metrics: %s", exc)

    cfg = current_app.config
    tms_mock = bool(cfg.get("TMS_MOCK_MODE", False))
    tms_key_set = bool(cfg.get("TMS_API_KEY"))
    gemini_key_set = bool(cfg.get("GEMINI_API_KEY"))

    active_convs = db.session.query(func.count(Conversation.id)).filter(Conversation.status.in_(("active", "awaiting_confirmation"))).scalar() or 0
    total_execs = db.session.query(func.count(AgentExecution.id)).scalar() or 0
    failed_ops = db.session.query(func.count(Resolution.id)).filter(Resolution.tms_writeback_status == "failed").scalar() or 0

    return {
        "cpu_usage": cpu_pct,
        "memory_usage": mem_pct,
        "tms_status": "Mock Mode" if tms_mock else ("Configured" if tms_key_set else "API Key Missing"),
        "tms_rate_limit_rpm": cfg.get("TMS_RATE_LIMIT_RPM", 30),
        "ai_provider": f"Gemini ({cfg.get('GEMINI_MODEL')})" if gemini_key_set else "Rule Engine (Fallback Ready)",
        "ai_configured": gemini_key_set,
        "active_conversations": active_convs,
        "agent_executions": total_execs,
        "failed_operations": failed_ops,
        "database_connected": True,
    }
