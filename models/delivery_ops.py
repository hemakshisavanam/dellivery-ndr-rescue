from datetime import datetime, timezone
from extensions import db


class ShipmentAssignment(db.Model):
    __tablename__ = "shipment_assignments"

    id = db.Column(db.Integer, primary_key=True)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    awb = db.Column(db.String(64), nullable=False, index=True)
    agent_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    assigned_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    # active, reassigned, completed, cancelled
    status = db.Column(db.String(32), nullable=False, default="active", index=True)
    priority = db.Column(db.String(16), nullable=False, default="normal")  # low, normal, high, urgent
    notes = db.Column(db.String(255), nullable=True)

    assigned_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)
    completed_at = db.Column(db.DateTime, nullable=True)

    shipment = db.relationship("Shipment", backref=db.backref("assignments", lazy="dynamic"))
    agent = db.relationship("User", foreign_keys=[agent_user_id])
    assigned_by = db.relationship("User", foreign_keys=[assigned_by_user_id])

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "awb": self.awb,
            "agent_user_id": self.agent_user_id,
            "agent_name": self.agent.name if self.agent else None,
            "status": self.status,
            "priority": self.priority,
            "notes": self.notes,
            "assigned_at": self.assigned_at.isoformat() if self.assigned_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
        }


class DeliveryAttempt(db.Model):
    __tablename__ = "delivery_attempts"

    id = db.Column(db.Integer, primary_key=True)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    awb = db.Column(db.String(64), nullable=False, index=True)
    agent_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)

    attempt_no = db.Column(db.Integer, nullable=False, default=1)
    # delivered, failed, rescheduled, refused, customer_unavailable
    outcome = db.Column(db.String(32), nullable=False, index=True)
    failure_reason = db.Column(db.String(120), nullable=True)
    remarks = db.Column(db.String(255), nullable=True)
    pod_reference = db.Column(db.String(180), nullable=True)
    attempted_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)

    shipment = db.relationship("Shipment", backref=db.backref("delivery_attempts", lazy="dynamic"))
    agent = db.relationship("User", foreign_keys=[agent_user_id])

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "awb": self.awb,
            "agent_user_id": self.agent_user_id,
            "agent_name": self.agent.name if self.agent else None,
            "attempt_no": self.attempt_no,
            "outcome": self.outcome,
            "failure_reason": self.failure_reason,
            "remarks": self.remarks,
            "pod_reference": self.pod_reference,
            "attempted_at": self.attempted_at.isoformat() if self.attempted_at else None,
        }
