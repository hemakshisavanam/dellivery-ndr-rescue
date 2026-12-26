import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import Shipment, TimelineEvent, User
from services.pii_service import mask_phone
from services.shipment_lifecycle import InvalidTransitionError, transition_shipment_status


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        admin = User(name="Admin", email="admin@p5.local", role="admin")
        admin.set_password("Secret123!")
        agent = User(name="Agent", email="agent@p5.local", role="agent")
        agent.set_password("Secret123!")
        ship = Shipment(
            awb="DLVP5001", brand="Wakefit", ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="Ananya", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="1, MG Rd", city="Bengaluru", pincode="560001",
            cod_amount=999, status="ndr_open", source="test",
        )
        db.session.add_all([admin, agent, ship])
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_valid_lifecycle_and_terminal_lock(app):
    with app.app_context():
        s = Shipment.query.filter_by(awb="DLVP5001").first()
        # ndr_open -> reattempt_scheduled -> agent_assigned -> out_for_reattempt -> delivered
        for target in ("reattempt_scheduled", "agent_assigned", "out_for_reattempt", "delivered"):
            evt = transition_shipment_status(s, target, actor="system", reason=f"step {target}", commit=True)
            assert evt.new_status == target
            assert s.status == target

        # Cannot reopen terminal state 'delivered'
        with pytest.raises(InvalidTransitionError):
            transition_shipment_status(s, "ndr_open", actor="system")

        assert TimelineEvent.query.filter_by(awb="DLVP5001").count() == 4


def test_transition_api_and_rbac(app):
    with app.test_client() as c:
        # Agent MUST be blocked from manual lifecycle transitions
        c.post("/login", data={"email": "agent@p5.local", "password": "Secret123!"})
        assert c.post("/api/shipments/DLVP5001/transition", json={"status": "delivered"}).status_code == 403
        c.get("/logout")

        # Admin: illegal jump ndr_open -> delivered MUST be rejected (400)
        c.post("/login", data={"email": "admin@p5.local", "password": "Secret123!"})
        assert c.post("/api/shipments/DLVP5001/transition", json={"status": "delivered"}).status_code == 400

        # Admin: valid transition ndr_open -> reattempt_scheduled succeeds (200)
        r_ok = c.post("/api/shipments/DLVP5001/transition", json={"status": "reattempt_scheduled", "reason": "Verified"})
        assert r_ok.status_code == 200
        assert r_ok.get_json()["shipment"]["status"] == "reattempt_scheduled"
        assert "out_for_reattempt" in r_ok.get_json()["allowed_next_statuses"]

        # Shipment detail page renders cleanly
        assert c.get("/shipments/DLVP5001").status_code == 200
