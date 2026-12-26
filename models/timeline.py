import json
from datetime import datetime, timezone
from extensions import db


class TimelineEvent(db.Model):
    __tablename__ = "timeline_events"

    id = db.Column(db.Integer, primary_key=True)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    awb = db.Column(db.String(64), nullable=False, index=True)
    event_type = db.Column(db.String(64), nullable=False, index=True)
    previous_status = db.Column(db.String(48), nullable=True)
    new_status = db.Column(db.String(48), nullable=True)
    title = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=True)
    actor = db.Column(db.String(64), nullable=False, default="system")  # system, ai, human, customer, tms
    status = db.Column(db.String(32), nullable=False, default="info")  # info, success, warning, error
    metadata_json = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)

    @property
    def metadata_dict(self) -> dict:
        if not self.metadata_json:
            return {}
        try:
            return json.loads(self.metadata_json)
        except (ValueError, TypeError):
            return {}

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "awb": self.awb,
            "event_type": self.event_type,
            "title": self.title,
            "description": self.description,
            "actor": self.actor,
            "status": self.status,
            "metadata": self.metadata_dict,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
