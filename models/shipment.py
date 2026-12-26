import json
from datetime import datetime, timezone
from extensions import db


class Shipment(db.Model):
    __tablename__ = "shipments"

    id = db.Column(db.Integer, primary_key=True)
    awb = db.Column(db.String(64), unique=True, nullable=False, index=True)
    brand = db.Column(db.String(120), nullable=False, index=True)
    status = db.Column(db.String(48), nullable=False, default="ndr_open", index=True)
    ndr_reason = db.Column(db.String(64), nullable=False, index=True)
    courier_remark = db.Column(db.String(255), nullable=True)
    attempt_no = db.Column(db.Integer, nullable=False, default=1)
    payment_mode = db.Column(db.String(24), nullable=False, default="COD")
    cod_amount = db.Column(db.Integer, nullable=False, default=0)

    customer_name = db.Column(db.String(120), nullable=False)
    customer_phone_raw = db.Column(db.String(32), nullable=True)  # never sent to LLM/logs
    customer_phone_masked = db.Column(db.String(32), nullable=False)
    preferred_language = db.Column(db.String(16), nullable=True, index=True)

    address_line1 = db.Column(db.String(255), nullable=False)
    landmark = db.Column(db.String(180), nullable=True)
    city = db.Column(db.String(80), nullable=False, index=True)
    pincode = db.Column(db.String(12), nullable=False, index=True)

    items_json = db.Column(db.Text, nullable=False, default="[]")
    is_opted_out = db.Column(db.Boolean, default=False, nullable=False, index=True)
    source = db.Column(db.String(32), nullable=False, default="dataset")  # dataset, tms, eval

    tms_last_synced_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    ndr_events = db.relationship("NDREvent", backref="shipment", lazy="dynamic", cascade="all, delete-orphan")
    conversations = db.relationship("Conversation", backref="shipment", lazy="dynamic", cascade="all, delete-orphan")
    resolutions = db.relationship("Resolution", backref="shipment", lazy="dynamic", cascade="all, delete-orphan")
    timeline_events = db.relationship(
        "TimelineEvent",
        backref="shipment",
        lazy="dynamic",
        cascade="all, delete-orphan",
        order_by="TimelineEvent.created_at.asc()",
    )

    @property
    def items(self) -> list:
        try:
            return json.loads(self.items_json or "[]")
        except (ValueError, TypeError):
            return []

    @property
    def masked_address(self) -> str:
        parts = self.address_line1.split(",") if self.address_line1 else []
        area = parts[-1].strip() if len(parts) > 1 else "Area masked"
        pin_masked = (self.pincode[:3] + "XXX") if self.pincode and len(self.pincode) == 6 else "XXXXXX"
        return f"***, {area}, {self.city} - {pin_masked}"

    def safe_context(self) -> dict:
        """Context safe to pass to AI prompts (zero phone numbers, zero full address)."""
        return {
            "awb": self.awb,
            "brand": self.brand,
            "status": self.status,
            "ndr_reason": self.ndr_reason,
            "courier_remark": self.courier_remark,
            "attempt_no": self.attempt_no,
            "payment_mode": self.payment_mode,
            "cod_amount": self.cod_amount,
            "city": self.city,
            "preferred_language": self.preferred_language,
            "items": [i.get("name", "item") for i in self.items],
        }

    def to_dict(self, include_details: bool = False) -> dict:
        data = {
            "id": self.id,
            "awb": self.awb,
            "brand": self.brand,
            "status": self.status,
            "ndr_reason": self.ndr_reason,
            "courier_remark": self.courier_remark,
            "attempt_no": self.attempt_no,
            "payment_mode": self.payment_mode,
            "cod_amount": self.cod_amount,
            "customer_name": self.customer_name,
            "customer_phone_masked": self.customer_phone_masked,
            "preferred_language": self.preferred_language or "auto",
            "city": self.city,
            "pincode": self.pincode,
            "is_opted_out": self.is_opted_out,
            "source": self.source,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        if include_details:
            data["masked_address"] = self.masked_address
            data["items"] = self.items
            data["landmark"] = self.landmark
        return data
