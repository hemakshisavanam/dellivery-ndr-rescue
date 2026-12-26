from datetime import datetime, timezone
from extensions import db


class NDREvent(db.Model):
    __tablename__ = "ndr_events"

    id = db.Column(db.Integer, primary_key=True)
    ndr_id = db.Column(db.String(64), unique=True, nullable=False, index=True)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    awb = db.Column(db.String(64), nullable=False, index=True)
    reason_code = db.Column(db.String(64), nullable=False, index=True)
    courier_remark = db.Column(db.String(255), nullable=True)
    attempt_no = db.Column(db.Integer, nullable=False, default=1)
    attempted_at = db.Column(db.DateTime, nullable=False, index=True)
    status = db.Column(db.String(32), nullable=False, default="open", index=True)  # open, processing, resolved, escalated, closed
    raw_payload_masked = db.Column(db.Text, nullable=True)
    source = db.Column(db.String(32), nullable=False, default="dataset")  # dataset, tms_poll, webhook, sandbox
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "ndr_id": self.ndr_id,
            "awb": self.awb,
            "reason_code": self.reason_code,
            "courier_remark": self.courier_remark,
            "attempt_no": self.attempt_no,
            "attempted_at": self.attempted_at.isoformat() if self.attempted_at else None,
            "status": self.status,
            "source": self.source,
        }
