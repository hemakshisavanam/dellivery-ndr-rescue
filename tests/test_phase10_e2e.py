import json
import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import (
    AgentExecution,
    AgentRegistry,
    AuditLog,
    DeliveryAttempt,
    Notification,
    ProofOfDelivery,
    Resolution,
    Shipment,
    ShipmentAssignment,
    TimelineEvent,
    User,
)
from services.agents.registry import AGENT_CATALOG
from services.multi_agent_orchestrator import MultiAgentOrchestrator
from services.ndr_service import upsert_ndr_record
from services.tms_client import TMSClient, get_mock_tms_backend


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        get_mock_tms_backend().reset()
        admin = User(name="Admin QA", email="admin@p10.local", role="admin")
        admin.set_password("Admin123!")
        ops = User(name="Ops QA", email="ops@p10.local", role="ops_lead")
        ops.set_password("OpsMgr123!")
        agent = User(name="Agent QA", email="agent@p10.local", role="agent")
        agent.set_password("Agent123!")
        db.session.add_all([admin, ops, agent])
        for meta in AGENT_CATALOG:
            db.session.add(
                AgentRegistry(
                    agent_key=meta["name"],
                    display_name=meta["display_name"],
                    category=meta["category"],
                    responsibility=meta["responsibility"],
                )
            )
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_full_16_step_end_to_end_delivery_rescue(app):
    """Import NDR -> Orchestrator -> Hinglish reschedule -> TMS mock write -> Assign -> Map -> Deliver w/ POD."""
    with app.app_context():
        agent_id = User.query.filter_by(email="agent@p10.local").first().id

        # 1-2. Import shipment & NDR event
        record = {
            "ndr_id": "NDR-E2E-001",
            "awb": "DLVE2E001",
            "brand": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Phone switched off",
            "attempt_no": 1,
            "attempted_at": "2026-12-26T08:00:00Z",
            "payment_mode": "COD",
            "cod_amount": 1199,
            "customer": {"name": "Suresh", "phone": "9876543210", "preferred_language": None},
            "address": {"line1": "24, Anna Salai", "city": "Chennai", "pincode": "600002"},
            "items": [{"sku": "SKU1", "name": "Earbuds", "qty": 1}],
        }
        ship, ndr, is_new = upsert_ndr_record(record, source="e2e", commit=True)
        assert is_new and ship.awb == "DLVE2E001" and ndr.status == "open"
        # Raw phone masked in DB display field
        assert "9876543210" not in ship.customer_phone_masked

        # 3-9. Orchestrator: outreach -> Hinglish reschedule -> confirm -> TMS mock write-back -> QA -> Notification
        orch = MultiAgentOrchestrator()
        tms = TMSClient(mock_mode=True)
        conv, _ = orch.start_conversation(ship, language="en", is_eval=False)
        orch.process_customer_message(conv, "Kal subah bhej do", tms_client=tms)
        assert conv.language == "hinglish"
        assert conv.status == "awaiting_confirmation"
        orch.process_customer_message(conv, "Haan sahi hai", tms_client=tms)
        assert conv.status == "resolved"
        assert ship.status == "reattempt_scheduled"
        assert Resolution.query.filter_by(awb="DLVE2E001", tms_writeback_status="success").count() == 1
        assert len(get_mock_tms_backend().applied_writes) == 1

    with app.test_client() as c:
        # 10-11. Ops Manager assigns delivery agent & verifies map marker
        c.post("/login", data={"email": "ops@p10.local", "password": "OpsMgr123!"})
        r_assign = c.post("/api/shipments/DLVE2E001/assign", json={"agent_user_id": agent_id})
        assert r_assign.status_code == 201
        map_resp = c.get(f"/api/map/shipments?agent_id={agent_id}").get_json()
        assert map_resp["total_markers"] == 1
        assert map_resp["shipments"][0]["awb"] == "DLVE2E001"
        assert "9876543210" not in json.dumps(map_resp)
        c.get("/logout")

        # 12-13. Delivery Agent logs successful delivery with POD reference
        c.post("/login", data={"email": "agent@p10.local", "password": "Agent123!"})
        r_del = c.post("/api/shipments/DLVE2E001/delivery-attempt", json={
            "outcome": "delivered",
            "remarks": "Delivered to customer",
            "pod_reference": "POD-E2E-001",
        })
        assert r_del.status_code == 201
        assert r_del.get_json()["shipment"]["status"] == "delivered"
        c.get("/logout")

        # 14-16. Admin verifies timeline, analytics, notifications, POD & audit history
        c.post("/login", data={"email": "admin@p10.local", "password": "Admin123!"})
        metrics = c.get("/api/metrics").get_json()
        assert metrics["kpis"]["total_shipments"] == 1
        assert metrics["kpis"]["rescued_shipments"] == 1

    with app.app_context():
        assert TimelineEvent.query.filter_by(awb="DLVE2E001").count() >= 5
        assert AgentExecution.query.filter_by(awb="DLVE2E001").count() >= 10
        assert DeliveryAttempt.query.filter_by(awb="DLVE2E001", outcome="delivered").count() == 1
        assert ProofOfDelivery.query.filter_by(awb="DLVE2E001", reference_code="POD-E2E-001").count() == 1
        assert ShipmentAssignment.query.filter_by(awb="DLVE2E001", status="completed").count() == 1
        assert Notification.query.filter_by(awb="DLVE2E001").count() >= 2
        assert AuditLog.query.count() >= 2
