import json
import uuid
from datetime import datetime, timezone
from extensions import db


class Conversation(db.Model):
    __tablename__ = "conversations"

    id = db.Column(db.String(64), primary_key=True, default=lambda: f"conv-{uuid.uuid4().hex[:12]}")
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    awb = db.Column(db.String(64), nullable=False, index=True)
    ndr_reason = db.Column(db.String(64), nullable=False)
    language = db.Column(db.String(16), nullable=False, default="en", index=True)

    # active, awaiting_confirmation, resolved, escalated, opted_out, closed
    status = db.Column(db.String(32), nullable=False, default="active", index=True)
    # ai or human
    handler_mode = db.Column(db.String(16), nullable=False, default="ai", index=True)
    assigned_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    takeover_reason = db.Column(db.String(255), nullable=True)

    # Pending action awaiting customer confirmation (JSON dict)
    pending_action_json = db.Column(db.Text, nullable=True)
    draft_slots_json = db.Column(db.Text, nullable=False, default="{}")
    final_action = db.Column(db.String(64), nullable=True, index=True)

    reminder_count = db.Column(db.Integer, nullable=False, default=0)
    is_opted_out = db.Column(db.Boolean, default=False, nullable=False, index=True)
    is_eval = db.Column(db.Boolean, default=False, nullable=False, index=True)

    # Optional per-conversation TMS API key (encrypted/ephemeral in memory; never logged)
    tms_api_key_ref = db.Column(db.String(255), nullable=True)

    started_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    last_message_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    resolved_at = db.Column(db.DateTime, nullable=True)

    messages = db.relationship(
        "Message",
        backref="conversation",
        lazy="dynamic",
        cascade="all, delete-orphan",
        order_by="Message.created_at.asc(), Message.id.asc()",
    )
    resolutions = db.relationship("Resolution", backref="conversation", lazy="dynamic")

    @property
    def pending_action(self) -> dict | None:
        if not self.pending_action_json:
            return None
        try:
            return json.loads(self.pending_action_json)
        except (ValueError, TypeError):
            return None

    @pending_action.setter
    def pending_action(self, value: dict | None) -> None:
        self.pending_action_json = json.dumps(value) if value is not None else None

    @property
    def draft_slots(self) -> dict:
        try:
            return json.loads(self.draft_slots_json or "{}")
        except (ValueError, TypeError):
            return {}

    @draft_slots.setter
    def draft_slots(self, value: dict) -> None:
        self.draft_slots_json = json.dumps(value or {})

    def to_dict(self, include_messages: bool = False) -> dict:
        data = {
            "id": self.id,
            "awb": self.awb,
            "ndr_reason": self.ndr_reason,
            "language": self.language,
            "status": self.status,
            "handler_mode": self.handler_mode,
            "takeover_reason": self.takeover_reason,
            "pending_action": self.pending_action,
            "final_action": self.final_action,
            "reminder_count": self.reminder_count,
            "is_opted_out": self.is_opted_out,
            "is_eval": self.is_eval,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "last_message_at": self.last_message_at.isoformat() if self.last_message_at else None,
            "resolved_at": self.resolved_at.isoformat() if self.resolved_at else None,
        }
        if include_messages:
            data["messages"] = [m.to_dict() for m in self.messages.all()]
        return data
