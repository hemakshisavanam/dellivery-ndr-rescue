import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import (
    AgentExecution,
    AgentRegistry,
    Customer,
    DeliveryAttempt,
    Escalation,
    ProofOfDelivery,
    RouteRecord,
    Shipment,
    ShipmentAssignment,
    TimelineEvent,
    User,
)
from services.pii_service import mask_phone


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()


def test_phase3_entities_and_relationships(app):
    with app.app_context():
        u = User(name="Agent P3", email="p3agent@t.local", role="agent")
        u.set_password("Pass123!")
        cust = Customer(name="Kavya", phone_masked=mask_phone("9876543210"), preferred_language="en")
        reg = AgentRegistry(agent_key="ndr_detection", display_name="NDR Detection Agent", category="Ingestion", responsibility="Detect NDR")
        ship = Shipment(
            awb="DLVP3001", brand="Wakefit", ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="Kavya", customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"), preferred_language="en",
            address_line1="10, Park St", city="Mumbai", pincode="400001", cod_amount=650, source="test",
        )
        db.session.add_all([u, cust, reg, ship])
        db.session.flush()

        te = TimelineEvent(
            shipment_id=ship.id, awb=ship.awb, event_type="status_change",
            previous_status="ndr_open", new_status="agent_assigned", title="Assigned",
        )
        ex = AgentExecution(
            agent_name="ndr_detection", agent_id=reg.id, retry_count=1,
            shipment_id=ship.id, awb=ship.awb, task_description="Classify NDR", status="completed",
        )
        asn = ShipmentAssignment(shipment_id=ship.id, awb=ship.awb, agent_user_id=u.id, status="active")
        att = DeliveryAttempt(shipment_id=ship.id, awb=ship.awb, agent_user_id=u.id, attempt_no=1, outcome="delivered")
        db.session.add_all([te, ex, asn, att])
        db.session.flush()

        pod = ProofOfDelivery(shipment_id=ship.id, awb=ship.awb, delivery_attempt_id=att.id, reference_code="POD-99", received_by="Kavya")
        esc = Escalation(shipment_id=ship.id, awb=ship.awb, assigned_user_id=u.id, reason="Dispute", status="open")
        route = RouteRecord(agent_user_id=u.id, city="Mumbai", ordered_awbs_json='["DLVP3001"]', stop_count=1)
        db.session.add_all([pod, esc, route])
        db.session.commit()

        # Verify relationships
        assert reg.executions.count() == 1
        assert ex.retry_count == 1
        assert te.previous_status == "ndr_open" and te.new_status == "agent_assigned"
        assert ship.proofs_of_delivery.first().reference_code == "POD-99"
        assert ship.escalations.first().status == "open"
        assert att.proofs.count() == 1
        assert RouteRecord.query.filter_by(agent_user_id=u.id).first().stop_count == 1
