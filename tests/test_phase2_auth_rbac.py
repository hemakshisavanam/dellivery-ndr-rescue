import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import AuditLog, Shipment, ShipmentAssignment, User
from services.pii_service import mask_phone


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        admin = User(name="Super Admin", email="admin@t.local", role="admin")
        admin.set_password("Admin123!")
        ops = User(name="Ops Mgr", email="ops@t.local", role="ops_lead")
        ops.set_password("OpsMgr123!")
        agent = User(name="Field Agent", email="agent@t.local", role="agent")
        agent.set_password("Agent123!")
        viewer = User(name="Analyst", email="viewer@t.local", role="viewer")
        viewer.set_password("Viewer123!")
        s_assigned = Shipment(
            awb="DLVP2A", brand="boAt", ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="Assigned User", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="1, Main Rd", city="Mumbai", pincode="400001", cod_amount=500, source="test",
        )
        s_other = Shipment(
            awb="DLVP2B", brand="Wakefit", ndr_reason="ADDRESS_ISSUE",
            customer_name="Other User", customer_phone_raw="9123456780",
            customer_phone_masked=mask_phone("9123456780"), preferred_language="en",
            address_line1="2, Ring Rd", city="Delhi", pincode="110001", cod_amount=800, source="test",
        )
        db.session.add_all([admin, ops, agent, viewer, s_assigned, s_other])
        db.session.flush()
        db.session.add(ShipmentAssignment(shipment_id=s_assigned.id, awb="DLVP2A", agent_user_id=agent.id, status="active"))
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_unauthenticated_blocked(app):
    with app.test_client() as c:
        for path in ("/admin", "/assignments", "/my-deliveries", "/settings", "/logs", "/api/shipments", "/api/exports/shipments.csv"):
            assert c.get(path).status_code == 302


def test_admin_can_create_privileged_and_deactivate_account(app):
    with app.test_client() as c:
        c.post("/login", data={"email": "admin@t.local", "password": "Admin123!"})
        r = c.post("/api/admin/users", json={
            "name": "New Ops", "email": "newops@t.local", "password": "Password1!", "role": "ops_lead"
        })
        assert r.status_code == 201
        new_id = r.get_json()["user"]["id"]
        assert r.get_json()["user"]["role"] == "ops_lead"

        # Deactivate new user
        rt = c.post(f"/api/admin/users/{new_id}/toggle")
        assert rt.status_code == 200
        assert rt.get_json()["user"]["is_active"] is False
        c.get("/logout")

        # Deactivated user MUST be blocked from logging in
        rl = c.post("/login", data={"email": "newops@t.local", "password": "Password1!"})
        assert rl.status_code == 200
        assert b"deactivated" in rl.data

        with app.app_context():
            assert AuditLog.query.filter_by(action="admin_create_user").count() == 1
            assert AuditLog.query.filter_by(action="login_blocked_inactive").count() == 1


def test_role_matrix_admin_ops_agent_viewer(app):
    with app.test_client() as c:
        # Ops Manager: allowed /assignments, /logs, exports; BLOCKED /settings and /api/admin/users POST
        c.post("/login", data={"email": "ops@t.local", "password": "OpsMgr123!"})
        assert c.get("/assignments").status_code == 200
        assert c.get("/logs").status_code == 200
        assert c.get("/api/exports/shipments.csv").status_code == 200
        assert c.get("/settings").status_code == 403
        assert c.post("/api/admin/users", json={"name": "X", "email": "x@t.local", "password": "Password1!", "role": "admin"}).status_code == 403
        c.get("/logout")

        # Delivery Agent: sees ONLY assigned shipment DLVP2A, blocked from DLVP2B, /admin, /assignments, /logs, /settings, exports
        c.post("/login", data={"email": "agent@t.local", "password": "Agent123!"})
        assert c.get("/my-deliveries").status_code == 200
        assert c.get("/shipments/DLVP2A").status_code == 200
        assert c.get("/shipments/DLVP2B").status_code == 403
        api_ships = c.get("/api/shipments").get_json()["items"]
        assert [s["awb"] for s in api_ships] == ["DLVP2A"]
        for blocked in ("/admin", "/assignments", "/logs", "/settings", "/api/exports/shipments.csv", "/api/exports/agent-logs.csv"):
            assert c.get(blocked).status_code == 403, f"Agent should be blocked from {blocked}"
        c.get("/logout")

        # Viewer: read-only analytics/shipments, blocked from admin/assignments/settings/logs/exports
        c.post("/login", data={"email": "viewer@t.local", "password": "Viewer123!"})
        assert c.get("/analytics").status_code == 200
        for blocked in ("/admin", "/assignments", "/logs", "/settings", "/api/exports/shipments.csv"):
            assert c.get(blocked).status_code == 403, f"Viewer should be blocked from {blocked}"
