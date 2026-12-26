"""
Reference city-center coordinates for the 10 real Indian pilot cities present in
data_raw/ndr_events.jsonl. Clearly labeled as city-level reference points
(NEVER represented as live vehicle GPS coordinates).
"""
from models import Shipment, ShipmentAssignment, TimelineEvent, User

CITY_REFERENCE_COORDS: dict[str, tuple[float, float]] = {
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Bengaluru": (12.9716, 77.5946),
    "Hyderabad": (17.3850, 78.4867),
    "Pune": (18.5204, 73.8567),
    "Chennai": (13.0827, 80.2707),
    "Coimbatore": (11.0168, 76.9558),
    "Lucknow": (26.8467, 80.9462),
    "Patna": (25.5941, 85.1376),
    "Jaipur": (26.9124, 75.7873),
}

COORDINATE_SOURCE_LABEL = "City-level reference (not live GPS)"


def build_map_shipments(
    *,
    status: str = "",
    city: str = "",
    brand: str = "",
    q: str = "",
    agent_user_id: int | None = None,
    limit: int = 300,
) -> dict:
    """Return PII-masked shipment markers + city status analytics from the live DB."""
    query = Shipment.query
    if agent_user_id is not None:
        assigned_ids = [
            r[0]
            for r in ShipmentAssignment.query.with_entities(ShipmentAssignment.shipment_id)
            .filter_by(agent_user_id=agent_user_id, status="active")
            .all()
        ]
        query = query.filter(Shipment.id.in_(assigned_ids)) if assigned_ids else query.filter(Shipment.id == -1)

    if status:
        query = query.filter(Shipment.status == status)
    if city:
        query = query.filter(Shipment.city == city)
    if brand:
        query = query.filter(Shipment.brand == brand)
    if q:
        like = f"%{q}%"
        query = query.filter(Shipment.awb.ilike(like) | Shipment.brand.ilike(like) | Shipment.city.ilike(like))

    rows = query.order_by(Shipment.updated_at.desc(), Shipment.id.asc()).limit(min(500, limit)).all()
    markers = []
    city_stats: dict[str, dict] = {}

    for s in rows:
        coords = CITY_REFERENCE_COORDS.get(s.city)
        if not coords:
            continue
        cs = city_stats.setdefault(
            s.city,
            {"city": s.city, "lat": coords[0], "lng": coords[1], "count": 0, "ndr_open": 0, "delivered": 0, "assigned": 0, "rto": 0},
        )
        cs["count"] += 1
        if s.status == "ndr_open":
            cs["ndr_open"] += 1
        elif s.status == "delivered":
            cs["delivered"] += 1
        elif s.status in ("agent_assigned", "out_for_reattempt"):
            cs["assigned"] += 1
        elif s.status == "rto_initiated":
            cs["rto"] += 1

        active_asn = s.assignments.filter_by(status="active").first()
        latest_evt = (
            TimelineEvent.query.filter_by(shipment_id=s.id)
            .order_by(TimelineEvent.created_at.desc(), TimelineEvent.id.desc())
            .first()
        )
        markers.append({
            "awb": s.awb,
            "brand": s.brand,
            "status": s.status,
            "ndr_reason": s.ndr_reason,
            "attempt_no": s.attempt_no,
            "city": s.city,
            "pincode": s.pincode,
            "cod_amount": s.cod_amount,
            "customer_name": s.customer_name,
            "customer_phone_masked": s.customer_phone_masked,
            "masked_address": s.masked_address,
            "preferred_language": s.preferred_language or "auto",
            "is_opted_out": s.is_opted_out,
            "assigned_agent_id": active_asn.agent_user_id if active_asn else None,
            "assigned_agent_name": active_asn.agent.name if active_asn and active_asn.agent else None,
            "priority": active_asn.priority if active_asn else "normal",
            "lat": coords[0],
            "lng": coords[1],
            "coordinate_source": COORDINATE_SOURCE_LABEL,
            "latest_event": latest_evt.title if latest_evt else "No timeline events",
            "updated_at": s.updated_at.isoformat() if s.updated_at else None,
        })

    cities = sorted(city_stats.values(), key=lambda c: -c["count"])

    return {
        "total_markers": len(markers),
        "coordinate_source": COORDINATE_SOURCE_LABEL,
        "cities": cities,
        "shipments": markers,
    }


def build_agent_route_plan(agent_user_id: int) -> dict:
    """
    Build a zone-grouped stop plan for an agent's active shipments.
    Honestly reports routing_mode as city/pincode grouping (no fabricated GPS/ETA).
    """
    from extensions import db
    agent = db.session.get(User, agent_user_id)
    if not agent:
        return {"error": "Agent not found", "stops": []}

    active = ShipmentAssignment.query.filter_by(agent_user_id=agent_user_id, status="active").all()
    stops = []
    for a in active:
        s = a.shipment
        coords = CITY_REFERENCE_COORDS.get(s.city)
        stops.append({
            "awb": s.awb,
            "city": s.city,
            "pincode": s.pincode,
            "status": s.status,
            "priority": a.priority,
            "lat": coords[0] if coords else None,
            "lng": coords[1] if coords else None,
            "coordinate_source": COORDINATE_SOURCE_LABEL if coords else "Unavailable",
        })
    stops.sort(key=lambda st: (st["city"], st["pincode"], st["awb"]))
    return {
        "agent_user_id": agent.id,
        "agent_name": agent.name,
        "routing_mode": "city_pincode_zone (no live GPS / OSRM configured)",
        "stop_count": len(stops),
        "stops": stops,
    }
