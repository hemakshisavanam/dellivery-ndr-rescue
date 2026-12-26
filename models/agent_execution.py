import uuid
from datetime import datetime, timezone
from extensions import db


class AgentExecution(db.Model):
    __tablename__ = "agent_executions"

    id = db.Column(db.Integer, primary_key=True)
    execution_id = db.Column(
        db.String(64),
        unique=True,
        nullable=False,
        index=True,
        default=lambda: f"exec-{uuid.uuid4().hex[:12]}",
    )
    agent_name = db.Column(db.String(64), nullable=False, index=True)
    agent_id = db.Column(db.Integer, db.ForeignKey("agent_registry.id"), nullable=True, index=True)
    retry_count = db.Column(db.Integer, nullable=False, default=0)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=True, index=True)
    awb = db.Column(db.String(64), nullable=True, index=True)
    conversation_id = db.Column(db.String(64), db.ForeignKey("conversations.id"), nullable=True, index=True)

    task_description = db.Column(db.String(255), nullable=False, default="")
    input_summary_masked = db.Column(db.Text, nullable=True)
    output_summary = db.Column(db.Text, nullable=True)
    next_agent = db.Column(db.String(64), nullable=True)

    # completed, running, waiting, failed, blocked, escalated
    status = db.Column(db.String(24), nullable=False, default="completed", index=True)
    duration_ms = db.Column(db.Float, nullable=False, default=0.0)
    error_details_masked = db.Column(db.Text, nullable=True)

    started_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)
    ended_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "execution_id": self.execution_id,
            "agent_name": self.agent_name,
            "shipment_id": self.shipment_id,
            "awb": self.awb,
            "conversation_id": self.conversation_id,
            "task_description": self.task_description,
            "input_summary_masked": self.input_summary_masked,
            "output_summary": self.output_summary,
            "next_agent": self.next_agent,
            "status": self.status,
            "duration_ms": round(self.duration_ms, 2),
            "error_details_masked": self.error_details_masked,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
        }
