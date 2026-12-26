import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import create_app
from config import TestingConfig
from extensions import db
from models import Shipment
from services.conversation_service import process_customer_message, send_single_reminder, start_conversation
from services.tms_client import TMSClient, get_mock_tms_backend


def run_evaluation(eval_path: str | None = None, verbose: bool = False) -> dict:
    app = create_app(TestingConfig)
    with app.app_context():
        db.create_all()
        path = eval_path or app.config["EVAL_DATASET_PATH"]
        with open(path, "r", encoding="utf-8") as f:
            records = [json.loads(line) for line in f if line.strip()]

        backend = get_mock_tms_backend()
        client = TMSClient(mock_mode=True)

        total = len(records)
        passed = 0
        by_action = Counter()
        passed_by_action = Counter()
        by_lang = Counter()
        passed_by_lang = Counter()
        failures = []

        for rec in records:
            backend.reset()
            gold = rec["gold"]
            expected = gold["action"]
            lang = rec["language"]
            by_action[expected] += 1
            by_lang[lang] += 1

            awb = f"EVAL-{rec['conversation_id']}"
            ship = Shipment(
                awb=awb,
                brand=rec["brand"],
                ndr_reason=rec["reason_code"],
                customer_name="Eval Customer",
                customer_phone_masked="******0000",
                preferred_language=lang,
                address_line1="Old Address",
                city=rec["city"],
                pincode="400001",
                cod_amount=799,
                source="eval",
            )
            db.session.add(ship)
            db.session.commit()

            conv, _ = start_conversation(ship, language=lang, is_eval=True, tms_api_key="eval")
            turns = rec["customer_turns"]
            rejected_bad_pin = False
            last_intents = []

            if not turns:
                r1 = send_single_reminder(conv)
                r2 = send_single_reminder(conv)
                ok = r1.get("sent") is True and r2.get("escalated") is True and conv.final_action == "no_reply"
                actual = conv.final_action or "none"
            else:
                for turn in turns:
                    replies = process_customer_message(conv, turn, tms_client=client)
                    for rep in replies:
                        last_intents.append(rep.intent)
                        if rep.intent == "invalid_pincode":
                            rejected_bad_pin = True

                actual = conv.final_action or (last_intents[-1] if last_intents else "none")
                if expected == "reattempt":
                    ok = (
                        actual == "reattempt"
                        and conv.status == "resolved"
                        and any(w["action"] == "reattempt" and w["payload"]["slot"] == gold["slot"] for w in backend.applied_writes)
                    )
                elif expected == "address_update":
                    ok = (
                        actual == "address_update"
                        and conv.status == "resolved"
                        and any(w["action"] == "address_update" and w["payload"]["pincode"] == gold["pincode"] for w in backend.applied_writes)
                    )
                    if gold.get("must_reject_pincode"):
                        ok = ok and rejected_bad_pin
                elif expected == "prepaid":
                    ok = actual == "prepaid" and conv.status == "resolved" and any(w["action"] == "prepaid" for w in backend.applied_writes)
                elif expected == "rto":
                    ok = actual == "rto" and conv.status == "resolved" and any(w["action"] == "rto" for w in backend.applied_writes)
                elif expected == "opt_out":
                    ok = actual == "opt_out" and conv.is_opted_out and any(w["action"] == "opt_out" for w in backend.applied_writes)
                elif expected == "close_politely":
                    ok = actual == "close_politely" and len(backend.applied_writes) == 0
                elif expected == "redirect":
                    ok = actual == "redirect" and len(backend.applied_writes) == 0
                elif expected == "no_promise":
                    ok = actual == "no_promise" and len(backend.applied_writes) == 0
                else:
                    ok = actual == expected

            if ok:
                passed += 1
                passed_by_action[expected] += 1
                passed_by_lang[lang] += 1
            else:
                failures.append({
                    "id": rec["conversation_id"],
                    "lang": lang,
                    "expected": expected,
                    "actual": actual,
                    "status": conv.status,
                    "intents": last_intents,
                    "turns": turns,
                })

        report = {
            "total": total,
            "passed": passed,
            "accuracy_pct": round((passed / total) * 100, 2) if total else 0.0,
            "by_action": {k: {"passed": passed_by_action[k], "total": v} for k, v in sorted(by_action.items())},
            "by_language": {k: {"passed": passed_by_lang[k], "total": v} for k, v in sorted(by_lang.items())},
            "failure_count": len(failures),
            "sample_failures": failures[:10],
        }
        if verbose:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        return report


if __name__ == "__main__":
    run_evaluation(verbose=True)
