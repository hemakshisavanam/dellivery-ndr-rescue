from datetime import datetime, timezone
from extensions import db


class Customer(db.Model):
    __tablename__ = "customers"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    phone_masked = db.Column(db.String(32), nullable=False, index=True)
    phone_hash = db.Column(db.String(64), unique=True, nullable=True, index=True)
    preferred_language = db.Column(db.String(16), nullable=True, index=True)
    is_opted_out = db.Column(db.Boolean, default=False, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "phone_masked": self.phone_masked,
            "preferred_language": self.preferred_language or "auto",
            "is_opted_out": self.is_opted_out,
        }


class AgentRegistry(db.Model):
    __tablename__ = "agent_registry"

    id = db.Column(db.Integer, primary_key=True)
    agent_key = db.Column(db.String(64), unique=True, nullable=False, index=True)
    display_name = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(48), nullable=False, default="Core")
    responsibility = db.Column(db.Text, nullable=False, default="")
    is_enabled = db.Column(db.Boolean, default=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    executions = db.relationship("AgentExecution", backref="registry_agent", lazy="dynamic")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "agent_key": self.agent_key,
            "display_name": self.display_name,
            "category": self.category,
            "responsibility": self.responsibility,
            "is_enabled": self.is_enabled,
        }


class Escalation(db.Model):
    __tablename__ = "escalations"

    id = db.Column(db.Integer, primary_key=True)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    awb = db.Column(db.String(64), nullable=False, index=True)
    conversation_id = db.Column(db.String(64), db.ForeignKey("conversations.id"), nullable=True, index=True)
    assigned_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    reason = db.Column(db.String(255), nullable=False)
    # open, in_review, resolved, closed
    status = db.Column(db.String(32), nullable=False, default="open", index=True)
    resolution_notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)
    resolved_at = db.Column(db.DateTime, nullable=True)

    shipment = db.relationship("Shipment", backref=db.backref("escalations", lazy="dynamic"))
    assigned_user = db.relationship("User", foreign_keys=[assigned_user_id])

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "awb": self.awb,
            "conversation_id": self.conversation_id,
            "assigned_user_id": self.assigned_user_id,
            "reason": self.reason,
            "status": self.status,
            "resolution_notes": self.resolution_notes,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class RouteRecord(db.Model):
    __tablename__ = "route_records"

    id = db.Column(db.Integer, primary_key=True)
    agent_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    city = db.Column(db.String(80), nullable=True, index=True)
    grouping_method = db.Column(db.String(48), nullable=False, default="city_pincode_zone")
    ordered_awbs_json = db.Column(db.Text, nullable=False, default="[]")
    stop_count = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)

    agent = db.relationship("User", foreign_keys=[agent_user_id])

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "agent_user_id": self.agent_user_id,
            "city": self.city,
            "grouping_method": self.grouping_method,
            "stop_count": self.stop_count,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class ProofOfDelivery(db.Model):
    __tablename__ = "proof_of_delivery"

    id = db.Column(db.Integer, primary_key=True)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    awb = db.Column(db.String(64), nullable=False, index=True)
    delivery_attempt_id = db.Column(db.Integer, db.ForeignKey("delivery_attempts.id"), nullable=True, index=True)
    reference_code = db.Column(db.String(120), nullable=False)
    received_by = db.Column(db.String(120), nullable=True)
    notes = db.Column(db.String(255), nullable=True)
    captured_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)

    shipment = db.relationship("Shipment", backref=db.backref("proofs_of_delivery", lazy="dynamic"))
    delivery_attempt = db.relationship("DeliveryAttempt", backref=db.backref("proofs", lazy="dynamic"))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "awb": self.awb,
            "delivery_attempt_id": self.delivery_attempt_id,
            "reference_code": self.reference_code,
            "received_by": self.received_by,
            "notes": self.notes,
            "captured_at": self.captured_at.isoformat() if self.captured_at else None,
        }
