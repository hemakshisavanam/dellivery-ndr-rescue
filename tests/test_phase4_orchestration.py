import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import AgentExecution, AgentRegistry, Escalation, Shipment, User
from services.agents.registry import AGENT_CATALOG
from services.multi_agent_orchestrator import MultiAgentOrchestrator
from services.pii_service import mask_phone
from services.tms_client import TMSClient, get_mock_tms_backend


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        get_mock_tms_backend().reset()
        u = User(name="Admin", email="admin@t.local", role="admin")
        u.set_password("Secret123!")
        db.session.add(u)
        for meta in AGENT_CATALOG:
            db.session.add(AgentRegistry(agent_key=meta["name"], display_name=meta["display_name"], category=meta["category"], responsibility=meta["responsibility"]))
        ship = Shipment(
            awb="DLVP4001", brand="Plum", ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="Meera", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="12, MG Rd", city="Chennai", pincode="600001", cod_amount=799, source="test",
        )
        db.session.add(ship)
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_honest_engine_type_classification():
    valid = {"rule_based", "hybrid_llm", "deterministic_service"}
    for meta in AGENT_CATALOG:
        assert meta.get("engine_type") in valid
    llm_agents = [m["name"] for m in AGENT_CATALOG if m["engine_type"] == "hybrid_llm"]
    assert llm_agents == ["intent_detection"]


def test_agent_detail_page_and_404(app):
    with app.test_client() as c:
        c.post("/login", data={"email": "admin@t.local", "password": "Secret123!"})
        assert c.get("/agents/safety_policy").status_code == 200
        assert c.get("/agents/nonexistent_agent").status_code == 404


def test_orchestrator_links_registry_fk_and_persists_escalation(app):
    with app.app_context():
        ship = Shipment.query.filter_by(awb="DLVP4001").first()
        orch = MultiAgentOrchestrator()
        tms = TMSClient(mock_mode=True)
        conv, _ = orch.start_conversation(ship, language="en", is_eval=False)
        orch.process_customer_message(conv, "You people are useless idiots, stop wasting my time", tms_client=tms)

        ex = AgentExecution.query.filter_by(awb="DLVP4001", agent_name="safety_policy").first()
        assert ex is not None and ex.agent_id is not None
        esc = Escalation.query.filter_by(awb="DLVP4001").first()
        assert esc is not None and esc.status == "open"
