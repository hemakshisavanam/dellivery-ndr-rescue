import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import Shipment, ShipmentAssignment, User
from services.map_service import COORDINATE_SOURCE_LABEL
from services.pii_service import mask_phone


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        admin = User(name="Admin", email="admin@p7.local", role="admin")
        admin.set_password("Secret123!")
        a1 = User(name="Agent One", email="a1@p7.local", role="agent")
        a1.set_password("Secret123!")
        a2 = User(name="Agent Two", email="a2@p7.local", role="agent")
        a2.set_password("Secret123!")
        s1 = Shipment(
            awb="DLVP7001", brand="Wakefit", ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="C1", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="1, Main Rd", city="Mumbai", pincode="400001", cod_amount=500,
            status="agent_assigned", source="test",
        )
        s2 = Shipment(
            awb="DLVP7002", brand="boAt", ndr_reason="ADDRESS_ISSUE",
            customer_name="C2", customer_phone_raw="9123456789",
            customer_phone_masked=mask_phone("9123456789"), preferred_language="hi",
            address_line1="2, Ring Rd", city="Delhi", pincode="110001", cod_amount=700,
            status="delivered", source="test",
        )
        db.session.add_all([admin, a1, a2, s1, s2])
        db.session.flush()
        db.session.add(ShipmentAssignment(shipment_id=s1.id, awb="DLVP7001", agent_user_id=a1.id, status="active", priority="high"))
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_map_rbac_route_plan_and_city_analytics(app):
    with app.app_context():
        a1_id = User.query.filter_by(email="a1@p7.local").first().id
        a2_id = User.query.filter_by(email="a2@p7.local").first().id

    with app.test_client() as c:
        # Admin sees both markers, city analytics, and can filter by agent_id
        c.post("/login", data={"email": "admin@p7.local", "password": "Secret123!"})
        data = c.get("/api/map/shipments").get_json()
        assert data["total_markers"] == 2
        assert data["coordinate_source"] == COORDINATE_SOURCE_LABEL
        delhi = next(ct for ct in data["cities"] if ct["city"] == "Delhi")
        assert delhi["delivered"] == 1
        filtered = c.get(f"/api/map/shipments?agent_id={a1_id}").get_json()
        assert [s["awb"] for s in filtered["shipments"]] == ["DLVP7001"]
        assert filtered["shipments"][0]["assigned_agent_name"] == "Agent One"
        assert c.get("/map").status_code == 200
        c.get("/logout")

        # Agent 1 sees ONLY assigned shipment DLVP7001 & own route; blocked from Agent 2 route
        c.post("/login", data={"email": "a1@p7.local", "password": "Secret123!"})
        ag_data = c.get("/api/map/shipments").get_json()
        assert [s["awb"] for s in ag_data["shipments"]] == ["DLVP7001"]
        rt = c.get(f"/api/map/route/{a1_id}")
        assert rt.status_code == 200
        assert rt.get_json()["stop_count"] == 1
        assert "no live GPS" in rt.get_json()["routing_mode"]
        assert c.get(f"/api/map/route/{a2_id}").status_code == 403
