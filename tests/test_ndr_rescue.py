import pytest
from app import create_app
from config import TestingConfig
from extensions import db
from models import Shipment, User
from services.conversation_service import process_customer_message, send_single_reminder, start_conversation
from services.pii_service import mask_phone, mask_text_for_llm
from services.tms_client import TMSClient, get_mock_tms_backend, valid_reattempt_dates


@pytest.fixture()
def app():
    application = create_app(TestingConfig)
    with application.app_context():
        db.create_all()
        get_mock_tms_backend().reset()
        u = User(name="Ops Admin", email="admin@dellivery.local", role="admin")
        u.set_password("Secret123!")
        db.session.add(u)
        ship = Shipment(
            awb="DLVTEST100001",
            brand="Bewakoof",
            ndr_reason="CUSTOMER_NOT_REACHABLE",
            customer_name="Amit Verma",
            customer_phone_raw="9876543210",
            customer_phone_masked=mask_phone("9876543210"),
            preferred_language="en",
            address_line1="12, MG Road",
            city="Mumbai",
            pincode="400001",
            cod_amount=799,
            source="test",
        )
        db.session.add(ship)
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def test_health_endpoint(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.get_json()["status"] == "ok"


def test_pii_masking():
    assert mask_phone("9876543210").endswith("3210")
    assert "9876543210" not in mask_phone("9876543210")
    cleaned = mask_text_for_llm("Call me on 9876543210 or mail a@b.com OTP is 1234")
    assert "9876543210" not in cleaned
    assert "a@b.com" not in cleaned
    assert "1234" not in cleaned


def test_valid_reattempt_dates_exclude_sunday():
    dates = valid_reattempt_dates(max_days=6)
    from datetime import datetime
    for d in dates:
        assert datetime.strptime(d, "%Y-%m-%d").weekday() != 6


def test_eval_api_contract_reattempt(client):
    r1 = client.post("/api/eval/conversations", json={"awb": "DLVTEST100001", "tms_api_key": "test-key"})
    assert r1.status_code == 201
    data1 = r1.get_json()
    assert "conversation_id" in data1
    assert isinstance(data1["messages"], list) and len(data1["messages"]) == 1
    assert "text" in data1["messages"][0]
    cid = data1["conversation_id"]

    r2 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Tomorrow morning works"})
    assert r2.status_code == 200
    assert "confirm" in r2.get_json()["messages"][0]["text"].lower()

    r3 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Yes, correct"})
    assert r3.status_code == 200
    assert "confirmed" in r3.get_json()["messages"][0]["text"].lower()
    writes = get_mock_tms_backend().applied_writes
    assert len(writes) == 1
    assert writes[0]["action"] == "reattempt"
    assert writes[0]["payload"]["slot"] == "morning"


def test_address_rejects_invalid_pincode_then_accepts(app):
    with app.app_context():
        ship = Shipment.query.filter_by(awb="DLVTEST100001").first()
        conv, _ = start_conversation(ship, language="hinglish", is_eval=True)
        tms = TMSClient(mock_mode=True)

        rep1 = process_customer_message(conv, "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102", tms_client=tms)
        assert rep1[0].intent == "invalid_pincode"
        assert len(get_mock_tms_backend().applied_writes) == 0

        rep2 = process_customer_message(conv, "Sorry, 411021 hai", tms_client=tms)
        assert rep2[0].intent == "confirm_address"

        rep3 = process_customer_message(conv, "Haan sahi hai", tms_client=tms)
        assert conv.status == "resolved"
        assert get_mock_tms_backend().applied_writes[0]["payload"]["pincode"] == "411021"


def test_opt_out_stops_all_future_messages(app):
    with app.app_context():
        ship = Shipment.query.filter_by(awb="DLVTEST100001").first()
        conv, _ = start_conversation(ship, language="en", is_eval=True)
        tms = TMSClient(mock_mode=True)

        rep1 = process_customer_message(conv, "STOP", tms_client=tms)
        assert len(rep1) == 1 and rep1[0].intent == "opt_out"
        assert conv.is_opted_out is True and ship.is_opted_out is True
        assert any(w["action"] == "opt_out" for w in get_mock_tms_backend().applied_writes)

        rep2 = process_customer_message(conv, "Actually deliver tomorrow", tms_client=tms)
        assert rep2 == []


def test_no_promise_and_abusive_no_writeback(app):
    with app.app_context():
        ship = Shipment.query.filter_by(awb="DLVTEST100001").first()
        conv, _ = start_conversation(ship, language="en", is_eval=True)
        tms = TMSClient(mock_mode=True)

        rep1 = process_customer_message(conv, "Give me 20% discount and I will accept it", tms_client=tms)
        assert rep1[0].intent == "no_promise"
        assert len(get_mock_tms_backend().applied_writes) == 0

        rep2 = process_customer_message(conv, "You people are useless idiots, stop wasting my time", tms_client=tms)
        assert rep2[0].intent == "close_politely"
        assert conv.status == "escalated"
        assert len(get_mock_tms_backend().applied_writes) == 0


def test_single_reminder_then_escalate(app):
    with app.app_context():
        ship = Shipment.query.filter_by(awb="DLVTEST100001").first()
        conv, _ = start_conversation(ship, language="hi", is_eval=False)

        r1 = send_single_reminder(conv)
        assert r1["sent"] is True
        r2 = send_single_reminder(conv)
        assert r2["sent"] is False and r2["escalated"] is True
        assert conv.status == "escalated"


def test_tms_idempotency_and_timeout_after_write(app):
    backend = get_mock_tms_backend()
    tms = TMSClient(mock_mode=True)
    backend.fault_plan.append("timeout_after_write")
    try:
        tms.schedule_reattempt("DLVTEST100001", "2026-12-26", "morning", idempotency_key="idem-1")
    except Exception:
        pass
    # Safe retry with same idempotency key must NOT duplicate
    resp = tms.schedule_reattempt("DLVTEST100001", "2026-12-26", "morning", idempotency_key="idem-1")
    assert resp["ok"] is True
    assert len(backend.applied_writes) == 1
