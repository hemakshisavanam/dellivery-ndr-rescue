import json
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import create_app
from extensions import db
from models import Conversation, Shipment
from services.ndr_service import import_ndr_jsonl
from services.conversation_service import start_conversation


def main():
    app = create_app()
    with app.app_context():
        db.create_all()
        ndr_path = app.config["NDR_DATASET_PATH"]
        stats = import_ndr_jsonl(ndr_path, source="dataset")
        print(f"NDR Import complete: {stats}")

        # Seed initial AI conversations for the first 10 shipments so the Operations Console is immediately rich & interactive
        if Conversation.query.filter_by(is_eval=False).count() == 0:
            sample_shipments = Shipment.query.order_by(Shipment.id.asc()).limit(10).all()
            for s in sample_shipments:
                start_conversation(s, language=s.preferred_language or "en", is_eval=False)
            print(f"Seeded {len(sample_shipments)} active pilot conversations for console demo.")


if __name__ == "__main__":
    main()
