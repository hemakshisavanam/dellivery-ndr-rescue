import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import Shipment, User
from services.map_service import COORDINATE_SOURCE_LABEL
from services.pii_service import mask_phone


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        admin = User(name="Super Admin", email="admin@dellivery.local", role="admin")
        admin.set_password("Secret123!")
        viewer = User(name="Read Viewer", email="viewer@dellivery.local", role="viewer")
        viewer.set_password("Secret123!")
        db.session.add_all([admin, viewer])

        s1 = Shipment(
            awb="DLVMAP001", brand="Wakefit", ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="Asha Rao", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="12, MG Road", city="Mumbai", pincode="400001", cod_amount=999,
            status="ndr_open", source="test",
        )
        s2 = Shipment(
            awb="DLVMAP002", brand="boAt", ndr_reason="ADDRESS_ISSUE",
            customer_name="Ravi Kumar", customer_phone_raw="9123456789",
            customer_phone_masked=mask_phone("9123456789"), preferred_language="hi",
            address_line1="45, Civil Lines", city="Delhi", pincode="110001", cod_amount=599,
            status="reattempt_scheduled", source="test",
        )
        db.session.add_all([s1, s2])
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_map_api_filters_and_honest_coordinate_label(app):
    with app.test_client() as c:
        c.post("/login", data={"email": "admin@dellivery.local", "password": "Secret123!"})
        r = c.get("/api/map/shipments")
        assert r.status_code == 200
        d = r.get_json()
        assert d["total_markers"] == 2
        assert d["coordinate_source"] == COORDINATE_SOURCE_LABEL
        # Verify PII is masked
        for m in d["shipments"]:
            assert "9876543210" not in m["customer_phone_masked"]
            assert "9123456789" not in m["customer_phone_masked"]

        # City filter
        r_city = c.get("/api/map/shipments?city=Mumbai")
        assert r_city.get_json()["total_markers"] == 1
        assert r_city.get_json()["shipments"][0]["awb"] == "DLVMAP001"

        # Status filter
        r_status = c.get("/api/map/shipments?status=reattempt_scheduled")
        assert r_status.get_json()["total_markers"] == 1
        assert r_status.get_json()["shipments"][0]["awb"] == "DLVMAP002"

        # Map page renders
        assert c.get("/map").status_code == 200


def test_admin_control_rbac(app):
    with app.test_client() as c:
        # Viewer MUST be blocked from /admin and role changes
        c.post("/login", data={"email": "viewer@dellivery.local", "password": "Secret123!"})
        assert c.get("/admin").status_code == 403
        with app.app_context():
            viewer_id = User.query.filter_by(email="viewer@dellivery.local").first().id
        assert c.post(f"/api/admin/users/{viewer_id}/role", json={"role": "admin"}).status_code == 403
        c.get("/logout")

        # Admin MUST succeed
        c.post("/login", data={"email": "admin@dellivery.local", "password": "Secret123!"})
        assert c.get("/admin").status_code == 200
        r_role = c.post(f"/api/admin/users/{viewer_id}/role", json={"role": "ops_lead"})
        assert r_role.status_code == 200
        assert r_role.get_json()["user"]["role"] == "ops_lead"
