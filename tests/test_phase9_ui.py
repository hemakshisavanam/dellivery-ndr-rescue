import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import Notification, Shipment, User
from services.pii_service import mask_phone


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        admin = User(name="Admin User", email="admin@p9.local", role="admin")
        admin.set_password("Secret123!")
        ops = User(name="Ops Manager", email="ops@p9.local", role="ops_lead")
        ops.set_password("Secret123!")
        agent = User(name="Field Agent", email="agent@p9.local", role="agent")
        agent.set_password("Secret123!")
        s = Shipment(
            awb="DLVP9001", brand="boAt", ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="C1", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="1, Main Rd", city="Mumbai", pincode="400001", cod_amount=499,
            status="ndr_open", source="test",
        )
        n = Notification(level="info", category="system", awb="DLVP9001", message="Test alert")
        db.session.add_all([admin, ops, agent, s, n])
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_phase9_all_pages_and_bell_across_roles(app):
    with app.test_client() as c:
        # Public pages
        for p in ("/", "/login", "/register"):
            assert c.get(p).status_code == 200

        # Admin sees every page
        c.post("/login", data={"email": "admin@p9.local", "password": "Secret123!"})
        for p in (
            "/dashboard", "/admin", "/agents", "/agents/safety_policy",
            "/workflow", "/shipments", "/assignments", "/workforce",
            "/my-deliveries", "/map", "/conversations", "/operations",
            "/analytics", "/notifications", "/jobs", "/logs", "/settings",
        ):
            assert c.get(p).status_code == 200, f"Admin failed on {p}"
        bell = c.get("/api/notifications?limit=6").get_json()
        assert bell["unread_count"] == 1
        assert b"agentChart" in c.get("/analytics").data
        c.get("/logout")

        # Ops Manager sees ops pages, blocked from /settings
        c.post("/login", data={"email": "ops@p9.local", "password": "Secret123!"})
        for p in ("/dashboard", "/assignments", "/workforce", "/map", "/analytics", "/jobs", "/logs", "/notifications"):
            assert c.get(p).status_code == 200, f"Ops failed on {p}"
        assert c.get("/settings").status_code == 403
        c.get("/logout")

        # Delivery Agent sees personal workspace & map, blocked from admin/ops pages
        c.post("/login", data={"email": "agent@p9.local", "password": "Secret123!"})
        for p in ("/my-deliveries", "/map", "/notifications", "/analytics"):
            assert c.get(p).status_code == 200, f"Agent failed on {p}"
        for p in ("/admin", "/assignments", "/workforce", "/jobs", "/logs", "/settings"):
            assert c.get(p).status_code == 403, f"Agent should be blocked on {p}"
