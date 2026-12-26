from datetime import datetime, timedelta, timezone
import json
import pytest

from app import create_app
from config import TestingConfig
from extensions import db
from models import (
    BackgroundJobRun,
    Conversation,
    Escalation,
    NDREvent,
    Notification,
    Resolution,
    Shipment,
    User,
)
from services.automation_service import (
    run_reminder_sweep,
    run_retry_failed_writebacks,
    run_sla_monitor,
)
from services.pii_service import mask_phone
from services.tms_client import TMSClient, get_mock_tms_backend


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        get_mock_tms_backend().reset()
        admin = User(name="Admin", email="admin@p8.local", role="admin")
        admin.set_password("Secret123!")
        agent = User(name="Agent", email="agent@p8.local", role="agent")
        agent.set_password("Secret123!")
        ship = Shipment(
            awb="DLVP8001", brand="Wakefit", ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="Riya", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="1, Main Rd", city="Mumbai", pincode="400001", cod_amount=500,
            status="ndr_open", source="test",
        )
        db.session.add_all([admin, agent, ship])
        db.session.flush()
        db.session.add(
            NDREvent(
                ndr_id="NDRP8001", shipment_id=ship.id, awb="DLVP8001",
                reason_code="CUSTOMER_NOT_REACHABLE", attempt_no=1,
                attempted_at=datetime.now(timezone.utc) - timedelta(hours=4),
                status="open", source="test",
            )
        )
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_sla_monitor_deduplicates_alerts(app):
    with app.app_context():
        run1 = run_sla_monitor(warning_hours=1.0, breach_hours=2.0, triggered_by="test")
        assert run1.status == "completed"
        assert json.loads(run1.result_summary)["breached"] == 1
        assert Notification.query.filter_by(awb="DLVP8001", category="sla_breached").count() == 1

        # Second sweep MUST NOT duplicate unread SLA breach notification
        run2 = run_sla_monitor(warning_hours=1.0, breach_hours=2.0, triggered_by="test")
        assert json.loads(run2.result_summary)["alerts_created"] == 0
        assert Notification.query.filter_by(awb="DLVP8001", category="sla_breached").count() == 1


def test_retry_failed_writebacks_and_max_retry_escalation(app):
    with app.app_context():
        ship = Shipment.query.filter_by(awb="DLVP8001").first()
        r_ok = Resolution(
            idempotency_key="idem-p8-retry",
            shipment_id=ship.id, awb="DLVP8001",
            resolution_type="reattempt", status="failed", customer_confirmed=True,
            payload_json=json.dumps({"date": "2026-12-28", "slot": "morning"}),
            tms_writeback_status="failed", retry_count=1,
        )
        db.session.add(r_ok)
        db.session.commit()

        run = run_retry_failed_writebacks(max_retries=3, tms_client=TMSClient(mock_mode=True))
        assert run.status == "completed"
        assert json.loads(run.result_summary)["succeeded"] == 1
        assert r_ok.tms_writeback_status == "success"
        assert len(get_mock_tms_backend().applied_writes) == 1

        # Max retries exceeded -> Escalation created instead of infinite retry
        r_max = Resolution(
            idempotency_key="idem-p8-max",
            shipment_id=ship.id, awb="DLVP8001",
            resolution_type="rto", status="failed", customer_confirmed=True,
            payload_json=json.dumps({"reason": "refused"}),
            tms_writeback_status="failed", retry_count=3,
        )
        db.session.add(r_max)
        db.session.commit()
        run_esc = run_retry_failed_writebacks(max_retries=3, tms_client=TMSClient(mock_mode=True))
        assert json.loads(run_esc.result_summary)["escalated"] == 1
        assert Escalation.query.filter_by(awb="DLVP8001", status="open").count() == 1


def test_reminder_sweep_respects_opt_out(app):
    with app.app_context():
        ship = Shipment.query.filter_by(awb="DLVP8001").first()
        old = datetime.now(timezone.utc) - timedelta(hours=2)
        c_active = Conversation(
            id="conv-p8-1", shipment_id=ship.id, awb="DLVP8001",
            ndr_reason="CUSTOMER_NOT_REACHABLE", language="en", status="active",
            handler_mode="ai", is_opted_out=False, last_message_at=old,
        )
        c_opt = Conversation(
            id="conv-p8-2", shipment_id=ship.id, awb="DLVP8001",
            ndr_reason="CUSTOMER_NOT_REACHABLE", language="en", status="opted_out",
            handler_mode="ai", is_opted_out=True, last_message_at=old,
        )
        db.session.add_all([c_active, c_opt])
        db.session.commit()

        run = run_reminder_sweep(inactive_minutes=30)
        summary = json.loads(run.result_summary)
        assert summary["sent"] == 1
        assert c_active.reminder_count == 1
        assert c_opt.reminder_count == 0


def test_notifications_and_jobs_ui_api_rbac(app):
    with app.test_client() as c:
        # Agent blocked from /jobs and /api/jobs/*
        c.post("/login", data={"email": "agent@p8.local", "password": "Secret123!"})
        assert c.get("/notifications").status_code == 200
        assert c.get("/jobs").status_code == 403
        assert c.get("/api/jobs/history").status_code == 403
        assert c.post("/api/jobs/run", json={"job_type": "sla_monitor"}).status_code == 403
        c.get("/logout")

        # Admin runs SLA job via API, views notifications, marks read
        c.post("/login", data={"email": "admin@p8.local", "password": "Secret123!"})
        assert c.get("/jobs").status_code == 200
        rj = c.post("/api/jobs/run", json={"job_type": "sla_monitor"})
        assert rj.status_code == 201
        assert rj.get_json()["job"]["status"] == "completed"

        ns = c.get("/api/notifications?unread=1").get_json()
        assert ns["unread_count"] >= 1
        nid = ns["items"][0]["id"]
        assert c.post(f"/api/notifications/{nid}/read").status_code == 200
        assert c.get("/api/sla/summary").status_code == 200
        with app.app_context():
            assert BackgroundJobRun.query.count() == 1
