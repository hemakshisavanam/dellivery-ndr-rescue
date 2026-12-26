import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import AgentExecution, Shipment, User
from services.agents import AGENT_CATALOG, ToolPermissionError, ToolRegistry, create_all_agents
from services.multi_agent_orchestrator import MultiAgentOrchestrator
from services.pii_service import mask_phone
from services.tms_client import TMSClient, get_mock_tms_backend


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        get_mock_tms_backend().reset()
        u = User(name="Ops Admin", email="admin@dellivery.local", role="admin")
        u.set_password("Secret123!")
        db.session.add(u)
        ship = Shipment(
            awb="DLVMA100001",
            brand="boAt",
            ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="Priya Nair",
            customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"),
            preferred_language="hinglish",
            address_line1="12, MG Road",
            city="Mumbai",
            pincode="400001",
            cod_amount=1299,
            source="test",
        )
        db.session.add(ship)
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_all_17_agents_registered():
    assert len(AGENT_CATALOG) == 17
    agents = create_all_agents()
    assert len(agents) == 17
    expected = {
        "ndr_detection", "language_intelligence", "intent_detection",
        "customer_conversation", "resolution_strategy", "address_validation",
        "delivery_scheduling", "payment_prepaid", "safety_policy",
        "tms_integration", "reminder", "human_escalation",
        "shipment_assignment", "route_optimization", "sla_priority",
        "quality_assurance", "notification",
    }
    assert set(agents.keys()) == expected


def test_tool_registry_blocks_unauthorized_tool():
    reg = ToolRegistry()
    reg.register("drop_db", lambda: "boom")
    with pytest.raises(ToolPermissionError):
        reg.call("intent_detection", ("classify_intent",), "drop_db")


def test_orchestrator_persists_real_agent_execution_sequence(app):
    with app.app_context():
        ship = Shipment.query.filter_by(awb="DLVMA100001").first()
        orch = MultiAgentOrchestrator()
        tms = TMSClient(mock_mode=True)

        conv, _ = orch.start_conversation(ship, language="hinglish", is_eval=False)
        orch.process_customer_message(conv, "Kal subah bhej do", tms_client=tms)
        orch.process_customer_message(conv, "Haan sahi hai", tms_client=tms)

        execs = AgentExecution.query.filter_by(awb="DLVMA100001").order_by(AgentExecution.id.asc()).all()
        names = [e.agent_name for e in execs]
        assert "ndr_detection" in names
        assert "language_intelligence" in names
        assert "intent_detection" in names
        assert "safety_policy" in names
        assert "resolution_strategy" in names
        assert "delivery_scheduling" in names
        assert "tms_integration" in names
        assert "quality_assurance" in names
        assert "notification" in names
        assert "customer_conversation" in names
        assert conv.status == "resolved"
        assert conv.tms_api_key_ref is None


def test_safety_agent_blocks_pii_and_discount_promise(app):
    with app.app_context():
        ship = Shipment.query.filter_by(awb="DLVMA100001").first()
        orch = MultiAgentOrchestrator()
        tms = TMSClient(mock_mode=True)
        conv, _ = orch.start_conversation(ship, language="en", is_eval=True)
        orch.process_customer_message(conv, "Give me 15% discount, call 9876543210", tms_client=tms)

        safety_exec = (
            AgentExecution.query.filter_by(awb="DLVMA100001", agent_name="safety_policy")
            .order_by(AgentExecution.id.desc())
            .first()
        )
        assert safety_exec is not None
        assert safety_exec.status == "blocked"
        assert "9876543210" not in (safety_exec.input_summary_masked or "")
        assert len(get_mock_tms_backend().applied_writes) == 0


def test_agent_ui_and_api_routes(app):
    with app.test_client() as c:
        c.post("/login", data={"email": "admin@dellivery.local", "password": "Secret123!"})
        for path in ("/agents", "/workflow", "/logs", "/settings", "/api/agents/status", "/api/agents/executions", "/api/system/health"):
            r = c.get(path)
            assert r.status_code == 200, f"{path} returned {r.status_code}"
        data = c.get("/api/agents/status").get_json()
        assert data["summary"]["total_agents"] == 17
