import pytest
from app import create_app, _ensure_default_accounts
from config import TestingConfig
from extensions import db
from models import AuditLog, Shipment, User
from services.pii_service import mask_phone


class EvalDemoConfig(TestingConfig):
    DEMO_EVALUATOR_EMAIL = "eval@dellivery.local"
    DEMO_EVALUATOR_PASSWORD = "EvalStrongPassword1!"
    DEFAULT_ADMIN_EMAIL = "admin@evaltest.local"
    DEFAULT_ADMIN_PASSWORD = "AdminStrongPassword1!"
    TESTING = False  # enable _ensure_default_accounts


@pytest.fixture()
def app():
    application = create_app(EvalDemoConfig)
    with application.app_context():
        db.create_all()
        ship = Shipment(
            awb="DLVEVALDEMO1", brand="Wakefit", ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="Demo Cust", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="1, Main Rd", city="Mumbai", pincode="400001", cod_amount=500,
            status="ndr_open", source="test",
        )
        db.session.add(ship)
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


def test_evaluator_provisioning_is_idempotent_and_preserves_password(app):
    with app.app_context():
        ev = User.query.filter_by(email="eval@dellivery.local").first()
        assert ev is not None and ev.role == "evaluator"
        assert ev.check_password("EvalStrongPassword1!") is True
        original_hash = ev.password_hash

        # Re-run provisioning -> MUST NOT duplicate or overwrite password
        app.config["DEMO_EVALUATOR_PASSWORD"] = "DifferentPassword99!"
        _ensure_default_accounts(app)
        assert User.query.filter_by(email="eval@dellivery.local").count() == 1
        assert User.query.filter_by(email="eval@dellivery.local").first().password_hash == original_hash


def test_evaluator_demo_login_and_strict_rbac(app):
    with app.test_client() as c:
        # Login page displays Evaluator Demo Login button with zero password leak
        login_html = c.get("/login").data
        assert b"Evaluator Demo Login" in login_html
        assert b"EvalStrongPassword1!" not in login_html

        # Wrong password rejected
        bad = c.post("/login", data={"email": "eval@dellivery.local", "password": "wrong"})
        assert b"Invalid email or password." in bad.data

        # Demo login button works and lands on /dashboard
        r = c.post("/demo-login", follow_redirects=False)
        assert r.status_code == 302 and r.headers["Location"].endswith("/dashboard")

        # Allowed read-only views
        for p in ("/dashboard", "/agents", "/workflow", "/shipments", "/shipments/DLVEVALDEMO1", "/map", "/analytics", "/notifications"):
            assert c.get(p).status_code == 200, f"Evaluator should view {p}"

        # Strictly blocked from admin/ops/mutating/TMS routes
        for p in ("/admin", "/assignments", "/workforce", "/jobs", "/logs", "/settings", "/api/exports/shipments.csv"):
            assert c.get(p).status_code == 403, f"Evaluator must be blocked from GET {p}"
        for p in (
            "/api/admin/import-dataset",
            "/api/shipments/DLVEVALDEMO1/assign",
            "/api/shipments/DLVEVALDEMO1/transition",
            "/api/shipments/DLVEVALDEMO1/start-chat",
            "/api/shipments/DLVEVALDEMO1/delivery-attempt",
            "/api/tms/poll",
            "/api/jobs/run",
        ):
            assert c.post(p, json={"status": "delivered", "job_type": "sla_monitor"}).status_code == 403, f"Evaluator must be blocked from POST {p}"

        with app.app_context():
            assert AuditLog.query.filter_by(action="evaluator_demo_login").count() == 1
