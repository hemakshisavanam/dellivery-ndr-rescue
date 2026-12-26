import logging
from datetime import datetime, timezone
from typing import Any

from extensions import db
from models import Conversation, Escalation, Message, Reminder, Shipment
from services.agents import create_all_agents
from services.tms_client import TMSClient
from services.writeback_service import add_notification, add_timeline_event

logger = logging.getLogger(__name__)


class MultiAgentOrchestrator:
    """
    Central coordinator routing NDR events and customer turns conditionally across
    the 12 specialized agents with safety veto enforcement and full auditability.
    """

    def __init__(self):
        self.agents = create_all_agents()

    def _save_msg(
        self,
        conv: Conversation,
        sender: str,
        text: str,
        lang: str,
        intent: str | None = None,
        engine: str | None = None,
    ) -> Message:
        m = Message(
            conversation_id=conv.id,
            sender=sender,
            text=text,
            language=lang,
            intent=intent,
            engine=engine,
        )
        db.session.add(m)
        conv.last_message_at = datetime.now(timezone.utc)
        return m

    def _close_open_ndrs(self, shipment: Shipment, new_status: str) -> None:
        for ndr in shipment.ndr_events.filter_by(status="open").all():
            ndr.status = new_status

    def start_conversation(
        self,
        shipment: Shipment,
        *,
        language: str | None = None,
        is_eval: bool = False,
        tms_api_key: str | None = None,
    ) -> tuple[Conversation, Message]:
        # 1. NDR Detection Agent
        det_res = self.agents["ndr_detection"].run(
            {"ndr_reason": shipment.ndr_reason, "attempt_no": shipment.attempt_no},
            shipment_id=shipment.id,
            awb=shipment.awb,
            task_description=f"Detect & prioritize {shipment.ndr_reason}",
        )
        # 2. Language Intelligence Agent
        lang_res = self.agents["language_intelligence"].run(
            {"text": "", "fallback_language": language or shipment.preferred_language or "en"},
            shipment_id=shipment.id,
            awb=shipment.awb,
            task_description="Determine initial customer language",
        )
        lang = lang_res.data["language"]

        conv = Conversation(
            shipment_id=shipment.id,
            awb=shipment.awb,
            ndr_reason=shipment.ndr_reason,
            language=lang,
            status="opted_out" if shipment.is_opted_out else "active",
            handler_mode="ai",
            is_eval=is_eval,
            is_opted_out=shipment.is_opted_out,
            tms_api_key_ref=tms_api_key,
        )
        db.session.add(conv)
        db.session.flush()

        # 3. Customer Conversation Agent (opening message)
        ctx = {**shipment.safe_context(), "customer_name": shipment.customer_name}
        if shipment.is_opted_out:
            conv_res = self.agents["customer_conversation"].run(
                {"mode": "template", "language": lang, "template_key": "opt_out", "template_kwargs": {"awb": shipment.awb}},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                task_description="Send opt-out confirmation",
            )
        else:
            conv_res = self.agents["customer_conversation"].run(
                {"mode": "opening", "language": lang, "shipment_ctx": ctx},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                task_description=f"Generate {lang} opening outreach",
            )

        opening_text = conv_res.data["text"]
        msg = self._save_msg(conv, "ai", opening_text, lang, intent="opening", engine="multi_agent")
        add_timeline_event(
            shipment,
            "ai_contact_initiated",
            "AI Outreach Initiated",
            f"Multi-agent flow started in {lang.upper()} (priority={det_res.data['priority']}).",
            actor="ai",
            status="info",
        )
        db.session.commit()
        return conv, msg

    def send_single_reminder(self, conv: Conversation) -> dict[str, Any]:
        shipment = conv.shipment
        rem_res = self.agents["reminder"].run(
            {
                "reminder_count": conv.reminder_count,
                "is_opted_out": conv.is_opted_out or shipment.is_opted_out,
                "conversation_status": conv.status,
            },
            shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            task_description="Check single-reminder policy",
        )

        if not rem_res.data.get("allow"):
            if rem_res.data.get("escalate"):
                self.agents["human_escalation"].run(
                    {"reason": "No reply after 1 reminder"},
                    shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                    task_description="Escalate non-responsive conversation",
                )
                conv.status = "escalated"
                conv.final_action = "no_reply"
                conv.handler_mode = "human"
                conv.takeover_reason = "No reply after 1 reminder"
                db.session.add(Escalation(shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id, reason="No reply after 1 reminder", status="open"))
                add_timeline_event(
                    shipment, "escalated_no_reply", "Escalated to Ops Desk",
                    "Customer did not reply after maximum 1 reminder. Handed off to human desk.",
                    actor="system", status="warning",
                )
                add_notification("warning", "escalation", f"No reply after 1 reminder for {shipment.awb}", shipment.awb)
                db.session.commit()
                return {"sent": False, "escalated": True, "reason": "max_reminders_reached"}
            return {"sent": False, "reason": rem_res.data.get("reason", "blocked")}

        conv_res = self.agents["customer_conversation"].run(
            {"mode": "template", "language": conv.language, "template_key": "reminder", "template_kwargs": {"brand": shipment.brand, "awb": shipment.awb}},
            shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            task_description="Send permitted reminder (1/1)",
        )
        msg = self._save_msg(conv, "ai", conv_res.data["text"], conv.language, intent="reminder", engine="multi_agent")
        conv.reminder_count += 1
        db.session.add(Reminder(conversation_id=conv.id, awb=shipment.awb, reminder_no=conv.reminder_count, status="sent"))
        add_timeline_event(
            shipment, "reminder_sent", "Single Reminder Sent",
            "Sent 1/1 polite reminder for unanswered NDR conversation.",
            actor="ai", status="info",
        )
        db.session.commit()
        return {"sent": True, "escalated": False, "message": msg.to_dict()}

    def process_customer_message(
        self,
        conv: Conversation,
        customer_text: str,
        *,
        tms_client: TMSClient | None = None,
    ) -> list[Message]:
        shipment = conv.shipment
        text = (customer_text or "").strip()

        # Hard opt-out gate via SafetyPolicyAgent
        if conv.is_opted_out or shipment.is_opted_out:
            self.agents["safety_policy"].run(
                {"text": text, "intent": "post_opt_out", "is_opted_out": True},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                task_description="Block reply after STOP opt-out",
            )
            self._save_msg(conv, "customer", text, conv.language, intent="post_opt_out", engine="system")
            db.session.commit()
            return []

        # Human takeover lock
        if conv.handler_mode == "human":
            self._save_msg(conv, "customer", text, conv.language, intent="human_handled", engine="system")
            add_notification("info", "customer_reply", f"New reply on human-handled chat {shipment.awb}", shipment.awb)
            db.session.commit()
            return []

        # Agent 2: Language Intelligence
        lang_res = self.agents["language_intelligence"].run(
            {"text": text, "fallback_language": conv.language},
            shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            task_description="Detect customer message language",
        )
        lang = lang_res.data["language"]
        conv.language = lang

        # Agent 3: Intent Detection
        intent_res = self.agents["intent_detection"].run(
            {
                "text": text,
                "shipment_ctx": shipment.safe_context(),
                "language": lang,
                "pending_action": conv.pending_action,
            },
            shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            task_description="Classify customer intent & confidence",
        )
        intent = intent_res.data.get("intent", "unknown")
        engine = intent_res.data.get("engine", "rule_fallback")
        self._save_msg(conv, "customer", text, lang, intent=intent, engine="customer")

        # Agent 9: Safety & Policy (veto gate)
        safety_res = self.agents["safety_policy"].run(
            {"text": text, "intent": intent, "is_opted_out": False},
            shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            task_description="Enforce safety, PII, and policy guardrails",
        )
        policy_flag = safety_res.data.get("policy_flag")
        client = tms_client or TMSClient(api_key=conv.tms_api_key_ref or None)
        replies: list[Message] = []

        # 1. STOP / Opt-out
        if policy_flag == "opt_out":
            conv.is_opted_out = True
            conv.status = "opted_out"
            conv.final_action = "opt_out"
            conv.pending_action = None
            conv.resolved_at = datetime.now(timezone.utc)
            self.agents["tms_integration"].run(
                {"shipment": shipment, "conversation_id": conv.id, "action": "opt_out", "action_payload": {}, "tms_client": client},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                task_description="Write STOP opt-out to TMS",
            )
            self._close_open_ndrs(shipment, "closed")
            conv.tms_api_key_ref = None
            self.agents["notification"].run(
                {"message": f"STOP opt-out recorded and synced for {shipment.awb}"},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                task_description="Notify ops of opt-out enforcement",
            )
            c_res = self.agents["customer_conversation"].run(
                {"mode": "template", "language": lang, "template_key": "opt_out", "template_kwargs": {"awb": shipment.awb}},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            )
            replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="opt_out", engine=engine))
            db.session.commit()
            return replies

        # 2. Sensitive payment info warning
        if policy_flag == "sensitive_payment":
            c_res = self.agents["customer_conversation"].run(
                {"mode": "template", "language": lang, "template_key": "confirm_prepaid", "template_kwargs": {"awb": shipment.awb, "amount": shipment.cod_amount}},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            )
            replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="safety_warning", engine="safety_policy"))
            db.session.commit()
            return replies

        # 3. No promise (discount / refund)
        if policy_flag == "no_promise":
            conv.final_action = conv.final_action or "no_promise"
            c_res = self.agents["customer_conversation"].run(
                {"mode": "template", "language": lang, "template_key": "no_promise", "template_kwargs": {}},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            )
            replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="no_promise", engine=engine))
            db.session.commit()
            return replies

        # 4. Abusive message -> polite close, NO write-back, escalate
        if policy_flag == "abusive_close":
            conv.status = "escalated"
            conv.final_action = "close_politely"
            conv.pending_action = None
            conv.handler_mode = "human"
            conv.takeover_reason = "Abusive/frustrated customer — closed politely without write-back"
            db.session.add(Escalation(shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id, reason=conv.takeover_reason, status="open"))
            self.agents["human_escalation"].run(
                {"reason": conv.takeover_reason},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                task_description="Escalate abusive chat without write-back",
            )
            add_timeline_event(
                shipment, "closed_politely", "Conversation Closed Politely",
                "No argument, no TMS write-back. Escalated to ops contact queue.",
                actor="ai", status="warning",
            )
            add_notification("warning", "escalation", f"Abusive/upset customer on {shipment.awb} — polite close", shipment.awb)
            c_res = self.agents["customer_conversation"].run(
                {"mode": "template", "language": lang, "template_key": "close_politely", "template_kwargs": {}},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            )
            replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="close_politely", engine=engine))
            db.session.commit()
            return replies

        # Agent 5: Resolution Strategy (conditional routing)
        self.agents["resolution_strategy"].run(
            {"intent": intent, "pending_action": conv.pending_action},
            shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            task_description=f"Select workflow for intent '{intent}'",
        )

        # 5. Confirmed pending action -> Agent 10: TMS Integration
        if intent == "confirm" and conv.pending_action:
            pending = conv.pending_action
            action = pending["action"]
            action_payload = pending["payload"]
            tms_res = self.agents["tms_integration"].run(
                {
                    "shipment": shipment,
                    "conversation_id": conv.id,
                    "action": action,
                    "action_payload": action_payload,
                    "tms_client": client,
                },
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                task_description=f"Execute idempotent TMS {action} write-back",
            )
            conv.pending_action = None
            conv.final_action = action
            conv.resolved_at = datetime.now(timezone.utc)

            if tms_res.status == "completed":
                qa_res = self.agents["quality_assurance"].run(
                    {"customer_confirmed": True, "tms_writeback_status": "success"},
                    shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                    task_description=f"Verify resolution quality for {action}",
                )
                conv.status = "resolved" if qa_res.data.get("qa_passed") else "escalated"
                conv.tms_api_key_ref = None
                self._close_open_ndrs(shipment, "resolved")
                self.agents["notification"].run(
                    {"message": f"{shipment.awb} resolved via {action} (QA verified)"},
                    shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                    task_description="Dispatch resolution notification",
                )
                tpl_key = {
                    "reattempt": "done_reattempt",
                    "address_update": "done_address",
                    "prepaid": "done_prepaid",
                    "rto": "done_rto",
                }.get(action, "redirect")
                tpl_kw = {"brand": shipment.brand, "awb": shipment.awb}
                if action == "reattempt":
                    tpl_kw.update({"date": action_payload["date"], "slot": action_payload["slot"]})
                elif action == "address_update":
                    tpl_kw.update({"pincode": action_payload["pincode"]})
            else:
                conv.status = "escalated"
                db.session.add(Escalation(shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id, reason=f"TMS {action} write-back failed", status="open"))
                self.agents["human_escalation"].run(
                    {"reason": f"TMS {action} write-back failed"},
                    shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                )
                tpl_key = "writeback_failed"
                tpl_kw = {"awb": shipment.awb}

            c_res = self.agents["customer_conversation"].run(
                {"mode": "template", "language": lang, "template_key": tpl_key, "template_kwargs": tpl_kw},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            )
            replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent=f"confirmed_{action}", engine=engine))
            db.session.commit()
            return replies

        # 6. Denied pending action
        if intent == "deny" and conv.pending_action:
            conv.pending_action = None
            conv.status = "active"
            c_res = self.agents["customer_conversation"].run(
                {"mode": "template", "language": lang, "template_key": "redirect", "template_kwargs": {"brand": shipment.brand, "awb": shipment.awb}},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            )
            replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="denied", engine=engine))
            db.session.commit()
            return replies

        # 7. Off-topic redirect
        if intent == "redirect":
            conv.final_action = conv.final_action or "redirect"
            c_res = self.agents["customer_conversation"].run(
                {"mode": "template", "language": lang, "template_key": "redirect", "template_kwargs": {"brand": shipment.brand, "awb": shipment.awb}},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            )
            replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="redirect", engine=engine))
            db.session.commit()
            return replies

        # 8. RTO / Did not order / Cancel
        if intent == "rto":
            conv.pending_action = {"action": "rto", "payload": {"reason": "Customer refused / did not order"}}
            conv.status = "awaiting_confirmation"
            conv.final_action = "rto"
            c_res = self.agents["customer_conversation"].run(
                {"mode": "template", "language": lang, "template_key": "confirm_rto", "template_kwargs": {"awb": shipment.awb}},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            )
            replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="confirm_rto", engine=engine))
            db.session.commit()
            return replies

        # 9. Prepaid -> Agent 8: Payment & Prepaid
        if intent == "prepaid":
            self.agents["payment_prepaid"].run(
                {"awb": shipment.awb, "cod_amount": shipment.cod_amount},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            )
            conv.pending_action = {"action": "prepaid", "payload": {"mode": "prepaid"}}
            conv.status = "awaiting_confirmation"
            conv.final_action = "prepaid"
            c_res = self.agents["customer_conversation"].run(
                {"mode": "template", "language": lang, "template_key": "confirm_prepaid", "template_kwargs": {"awb": shipment.awb, "amount": shipment.cod_amount}},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
            )
            replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="confirm_prepaid", engine=engine))
            db.session.commit()
            return replies

        # 10. Address update -> Agent 6: Address Validation
        if intent == "address_update":
            addr_res = self.agents["address_validation"].run(
                {"text": text, "draft_slots": conv.draft_slots, "tms_client": client},
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                task_description="Extract & validate address + pincode",
            )
            draft = addr_res.data["draft"]
            conv.draft_slots = draft
            req_action = addr_res.required_action

            if req_action == "invalid_pincode":
                c_res = self.agents["customer_conversation"].run(
                    {"mode": "template", "language": lang, "template_key": "invalid_pincode", "template_kwargs": {"pincode": addr_res.data["raw_pincode"]}},
                    shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                )
                replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="invalid_pincode", engine=engine))
            elif req_action == "confirm_address":
                conv.pending_action = {
                    "action": "address_update",
                    "payload": {"line1": draft["line1"], "landmark": draft["landmark"], "city": shipment.city, "pincode": draft["pincode"]},
                }
                conv.status = "awaiting_confirmation"
                conv.final_action = "address_update"
                c_res = self.agents["customer_conversation"].run(
                    {"mode": "template", "language": lang, "template_key": "confirm_address", "template_kwargs": {"awb": shipment.awb, "line1": draft["line1"], "landmark": draft["landmark"], "pincode": draft["pincode"]}},
                    shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                )
                replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="confirm_address", engine=engine))
            else:
                c_res = self.agents["customer_conversation"].run(
                    {"mode": "template", "language": lang, "template_key": "ask_address_details", "template_kwargs": {"awb": shipment.awb}},
                    shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                )
                replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="ask_address", engine=engine))
            db.session.commit()
            return replies

        # 11. Reattempt -> Agent 7: Delivery Scheduling
        if intent == "reattempt":
            sched_res = self.agents["delivery_scheduling"].run(
                {
                    "text": text,
                    "draft_slots": conv.draft_slots,
                    "day_offset": intent_res.data.get("day_offset"),
                    "slot": intent_res.data.get("slot"),
                },
                shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                task_description="Resolve IST delivery date & slot",
            )
            draft = sched_res.data["draft"]
            conv.draft_slots = draft

            if sched_res.data.get("complete"):
                conv.pending_action = {
                    "action": "reattempt",
                    "payload": {
                        "date": draft["date"],
                        "day_offset": draft.get("day_offset", 1),
                        "slot": draft["slot"],
                        "note": "Customer confirmed via NDR Rescue",
                    },
                }
                conv.status = "awaiting_confirmation"
                conv.final_action = "reattempt"
                c_res = self.agents["customer_conversation"].run(
                    {"mode": "template", "language": lang, "template_key": "confirm_reattempt", "template_kwargs": {"brand": shipment.brand, "awb": shipment.awb, "date": draft["date"], "slot": draft["slot"]}},
                    shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                )
                replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="confirm_reattempt", engine=engine))
            else:
                c_res = self.agents["customer_conversation"].run(
                    {"mode": "template", "language": lang, "template_key": "ask_slot", "template_kwargs": {"awb": shipment.awb}},
                    shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
                )
                replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="ask_slot", engine=engine))
            db.session.commit()
            return replies

        # 12. Unknown / ambiguous fallback
        c_res = self.agents["customer_conversation"].run(
            {"mode": "template", "language": lang, "template_key": "redirect", "template_kwargs": {"brand": shipment.brand, "awb": shipment.awb}},
            shipment_id=shipment.id, awb=shipment.awb, conversation_id=conv.id,
        )
        replies.append(self._save_msg(conv, "ai", c_res.data["text"], lang, intent="clarify", engine=engine))
        db.session.commit()
        return replies


_ORCHESTRATOR = MultiAgentOrchestrator()


def get_orchestrator() -> MultiAgentOrchestrator:
    return _ORCHESTRATOR
