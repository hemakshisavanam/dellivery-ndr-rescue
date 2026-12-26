from datetime import datetime, timezone
from extensions import db


class Message(db.Model):
    __tablename__ = "messages"

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.String(64), db.ForeignKey("conversations.id"), nullable=False, index=True)
    sender = db.Column(db.String(16), nullable=False)  # customer, ai, human, system
    text = db.Column(db.Text, nullable=False)
    language = db.Column(db.String(16), nullable=True)
    intent = db.Column(db.String(64), nullable=True)
    engine = db.Column(db.String(32), nullable=True)  # gemini, rule_fallback, human, system
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "conversation_id": self.conversation_id,
            "sender": self.sender,
            "text": self.text,
            "language": self.language,
            "intent": self.intent,
            "engine": self.engine,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
