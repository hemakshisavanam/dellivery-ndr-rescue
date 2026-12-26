import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import Shipment, User
from services.pii_service import mask_phone


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        admin = User(name="Admin", email="admin@dellivery.local", role="admin")
        admin.set_password("Secret123!")
        agent1 = User(name="Agent One", email="a1@dellivery.local", role="agent")
        agent1.set_password("Secret123!")
        agent2 = User(name="Inactive Agent", email="a2@dellivery.local", role="agent", is_active_user=False)
        agent2.set_password("Secret123!")
        s1 = Shipment(
            awb="DLVOPS001", brand="Wakefit", ndr_reason="ADDRESS_ISSUE",
            customer_name="Rohan", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="12, MG Road", city="Pune", pincode="411001", cod_amount=1500,
            status="ndr_open", source="test",
        )
        db.session.add_all([admin, agent1, agent2, s1])
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_public_registration_blocks_privileged_roles(app):
    with app.test_client() as c:
        r = c.post("/register", data={
            "name": "Sneaky", "email": "sneaky@test.com",
            "password": "Password1!", "confirm_password": "Password1!",
            "role": "ops_lead",
        })
        assert r.status_code == 302
        with app.app_context():
            u = User.query.filter_by(email="sneaky@test.com").first()
            assert u is not None and u.role == "agent"


def test_assignment_flow_and_attempt_rbac(app):
    with app.app_context():
        a1_id = User.query.filter_by(email="a1@dellivery.local").first().id
        a2_id = User.query.filter_by(email="a2@dellivery.local").first().id

    with app.test_client() as c:
        # Admin assigns shipment
        c.post("/login", data={"email": "admin@dellivery.local", "password": "Secret123!"})
        assert c.get("/assignments").status_code == 200

        # Cannot assign to inactive agent
        r_inactive = c.post("/api/shipments/DLVOPS001/assign", json={"agent_user_id": a2_id})
        assert r_inactive.status_code == 400

        # Assign to active agent (auto least-loaded)
        r_assign = c.post("/api/shipments/DLVOPS001/assign", json={})
        assert r_assign.status_code == 201
        assert r_assign.get_json()["assignment"]["agent_user_id"] == a1_id

        # Duplicate active assignment returns same record safely
        r_dup = c.post("/api/shipments/DLVOPS001/assign", json={"agent_user_id": a1_id})
        assert r_dup.status_code == 201
        assert r_dup.get_json()["assignment"]["id"] == r_assign.get_json()["assignment"]["id"]

        # CSV export works
        r_csv = c.get("/api/exports/shipments.csv")
        assert r_csv.status_code == 200
        assert b"DLVOPS001" in r_csv.data
        r_logs_csv = c.get("/api/exports/agent-logs.csv")
        assert r_logs_csv.status_code == 200
        assert b"execution_id" in r_logs_csv.data
        c.get("/logout")

        # Delivery agent sees assigned shipment (with zone-grouped route) and logs delivered
        c.post("/login", data={"email": "a1@dellivery.local", "password": "Secret123!"})
        assert c.get("/my-deliveries").status_code == 200
        assert c.get("/assignments").status_code == 403
        r_del = c.post("/api/shipments/DLVOPS001/delivery-attempt", json={"outcome": "delivered", "remarks": "Handed to customer", "pod_reference": "POD-001"})
        assert r_del.status_code == 201
        assert r_del.get_json()["shipment"]["status"] == "delivered"
