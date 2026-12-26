from datetime import datetime, timezone
from extensions import db


class BackgroundJobRun(db.Model):
    __tablename__ = "background_job_runs"

    id = db.Column(db.Integer, primary_key=True)
    job_name = db.Column(db.String(80), nullable=False, index=True)
    job_type = db.Column(db.String(48), nullable=False, index=True)  # sla_monitor, retry_writebacks, reminder_sweep, tms_poll
    # running, completed, failed
    status = db.Column(db.String(24), nullable=False, default="running", index=True)
    triggered_by = db.Column(db.String(64), nullable=False, default="system")
    retry_count = db.Column(db.Integer, nullable=False, default=0)

    result_summary = db.Column(db.Text, nullable=True)
    error_message = db.Column(db.Text, nullable=True)
    duration_ms = db.Column(db.Float, nullable=False, default=0.0)

    started_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)
    completed_at = db.Column(db.DateTime, nullable=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "job_name": self.job_name,
            "job_type": self.job_type,
            "status": self.status,
            "triggered_by": self.triggered_by,
            "retry_count": self.retry_count,
            "result_summary": self.result_summary,
            "error_message": self.error_message,
            "duration_ms": round(self.duration_ms, 2),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
        }
