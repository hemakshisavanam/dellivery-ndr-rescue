import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import ProofOfDelivery, Shipment, User
from services.pii_service import mask_phone


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        admin = User(name="Admin", email="admin@p6.local", role="admin")
        admin.set_password("Secret123!")
        a1 = User(name="Agent One", email="a1@p6.local", role="agent")
        a1.set_password("Secret123!")
        a2 = User(name="Agent Two", email="a2@p6.local", role="agent")
        a2.set_password("Secret123!")
        s1 = Shipment(
            awb="DLVP6001", brand="Wakefit", ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="Dev", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="1, Main Rd", city="Mumbai", pincode="400001", cod_amount=899,
            status="ndr_open", source="test",
        )
        db.session.add_all([admin, a1, a2, s1])
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_workforce_metrics_pod_and_rbac(app):
    with app.app_context():
        a1_id = User.query.filter_by(email="a1@p6.local").first().id
        a2_id = User.query.filter_by(email="a2@p6.local").first().id

    with app.test_client() as c:
        c.post("/login", data={"email": "admin@p6.local", "password": "Secret123!"})
        assert c.post("/api/shipments/DLVP6001/assign", json={"agent_user_id": a1_id}).status_code == 201
        assert c.get("/workforce").status_code == 200
        assert c.get(f"/workforce/{a1_id}").status_code == 200
        c.get("/logout")

        # Agent 1 logs delivery with POD reference; blocked from /workforce list & Agent 2 profile
        c.post("/login", data={"email": "a1@p6.local", "password": "Secret123!"})
        assert c.get("/workforce").status_code == 403
        assert c.get(f"/workforce/{a1_id}").status_code == 200
        assert c.get(f"/workforce/{a2_id}").status_code == 403
        assert c.get("/api/workforce/performance").status_code == 403
        r_del = c.post("/api/shipments/DLVP6001/delivery-attempt", json={
            "outcome": "delivered", "remarks": "Signed", "pod_reference": "POD-P6-101"
        })
        assert r_del.status_code == 201
        c.get("/logout")

        # Admin checks real performance API & POD record
        c.post("/login", data={"email": "admin@p6.local", "password": "Secret123!"})
        perf = c.get("/api/workforce/performance").get_json()["agents"]
        p1 = next(p for p in perf if p["id"] == a1_id)
        assert p1["completed"] == 1
        assert p1["successful_deliveries"] == 1
        assert p1["success_rate_pct"] == 100.0
        with app.app_context():
            assert ProofOfDelivery.query.filter_by(reference_code="POD-P6-101").count() == 1
