import json
import uuid
from datetime import datetime, timezone
from extensions import db


class Resolution(db.Model):
    __tablename__ = "resolutions"

    id = db.Column(db.Integer, primary_key=True)
    idempotency_key = db.Column(db.String(128), unique=True, nullable=False, index=True, default=lambda: uuid.uuid4().hex)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    conversation_id = db.Column(db.String(64), db.ForeignKey("conversations.id"), nullable=True, index=True)
    awb = db.Column(db.String(64), nullable=False, index=True)

    # reattempt, address_update, prepaid, rto, opt_out, close_politely, escalate
    resolution_type = db.Column(db.String(48), nullable=False, index=True)
    status = db.Column(db.String(32), nullable=False, default="pending")  # pending, confirmed, synced, failed, skipped
    customer_confirmed = db.Column(db.Boolean, default=False, nullable=False)

    payload_json = db.Column(db.Text, nullable=False, default="{}")
    tms_writeback_status = db.Column(db.String(32), nullable=False, default="pending", index=True)  # pending, success, failed, retrying, skipped
    tms_response_json = db.Column(db.Text, nullable=True)
    retry_count = db.Column(db.Integer, nullable=False, default=0)
    last_error = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    @property
    def payload(self) -> dict:
        try:
            return json.loads(self.payload_json or "{}")
        except (ValueError, TypeError):
            return {}

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "idempotency_key": self.idempotency_key,
            "awb": self.awb,
            "conversation_id": self.conversation_id,
            "resolution_type": self.resolution_type,
            "status": self.status,
            "customer_confirmed": self.customer_confirmed,
            "payload": self.payload,
            "tms_writeback_status": self.tms_writeback_status,
            "retry_count": self.retry_count,
            "last_error": self.last_error,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
