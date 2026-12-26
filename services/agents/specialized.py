from typing import Any

from services.agents.base import AgentResult, BaseAgent, ToolRegistry
from services.ai_service import (
    analyze_message,
    extract_address_fields,
    format_opening_message,
    parse_day_offset,
    parse_slot,
    render_template,
)
from services.language_service import detect_language
from services.pii_service import contains_sensitive_payment_request, mask_text_for_llm
from services.tms_client import TMSClient, resolve_day_offset_date, valid_reattempt_dates
from services.writeback_service import execute_writeback


class NDRDetectionAgent(BaseAgent):
    name = "ndr_detection"
    display_name = "NDR Detection Agent"
    responsibility = "Classify failed shipment reason, priority, and initial routing."
    allowed_tools = ("read_shipment", "read_ndr")

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        reason = payload.get("ndr_reason", "CUSTOMER_NOT_REACHABLE")
        attempt_no = int(payload.get("attempt_no", 1))
        priority = "high" if attempt_no >= 2 or reason in ("ADDRESS_ISSUE", "CUSTOMER_REFUSED") else "normal"
        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=1.0,
            required_action="initiate_outreach",
            next_agent="language_intelligence",
            summary=f"Detected {reason} (attempt #{attempt_no}, priority={priority}).",
            data={"ndr_reason": reason, "attempt_no": attempt_no, "priority": priority},
        )


class LanguageIntelligenceAgent(BaseAgent):
    name = "language_intelligence"
    display_name = "Language Intelligence Agent"
    responsibility = "Detect EN/HI/Hinglish/TA language preference."
    allowed_tools = ("detect_language",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        text = payload.get("text", "")
        fallback = payload.get("fallback_language", "en")
        lang = detect_language(text, fallback=fallback) if text else (fallback if fallback in ("en", "hi", "hinglish", "ta") else "en")
        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=0.95 if text else 0.85,
            next_agent="intent_detection" if text else "customer_conversation",
            summary=f"Detected language: {lang}.",
            data={"language": lang, "fallback_used": not bool(text)},
        )


class IntentDetectionAgent(BaseAgent):
    name = "intent_detection"
    display_name = "Intent Detection Agent"
    responsibility = "Classify customer intent with confidence and missing details."
    allowed_tools = ("classify_intent",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        analysis = analyze_message(
            payload.get("text", ""),
            payload.get("shipment_ctx", {}),
            fallback_lang=payload.get("language", "en"),
            pending_action=payload.get("pending_action"),
        )
        intent = analysis.get("intent", "unknown")
        engine = analysis.get("engine", "rule_fallback")
        confidence = 0.96 if intent not in ("unknown", "empty") else 0.35
        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=confidence,
            required_action=intent,
            next_agent="safety_policy",
            summary=f"Intent='{intent}' (confidence={confidence:.2f}, engine={engine}).",
            data={**analysis, "confidence": confidence},
        )


class SafetyPolicyAgent(BaseAgent):
    name = "safety_policy"
    display_name = "Safety & Policy Agent"
    responsibility = "Enforce STOP, PII masking, no-promise rules, and payment safety."
    allowed_tools = ("mask_pii", "check_sensitive_payment")

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        text = payload.get("text", "")
        intent = payload.get("intent", "unknown")
        is_opted_out = bool(payload.get("is_opted_out", False))
        masked = mask_text_for_llm(text)

        if is_opted_out:
            return AgentResult(
                agent=self.name,
                status="blocked",
                confidence=1.0,
                required_action="halt_all_messaging",
                next_agent=None,
                summary="Blocked: customer previously opted out (STOP).",
                data={"approved": False, "policy_flag": "opted_out", "masked_text": masked},
            )
        if intent == "opt_out":
            return AgentResult(
                agent=self.name,
                status="completed",
                confidence=1.0,
                required_action="opt_out",
                next_agent="tms_integration",
                summary="STOP detected — enforcing immediate opt-out.",
                data={"approved": True, "policy_flag": "opt_out", "masked_text": masked},
            )
        if intent == "sensitive_payment_warning" or contains_sensitive_payment_request(text):
            return AgentResult(
                agent=self.name,
                status="blocked",
                confidence=1.0,
                required_action="sensitive_payment_warning",
                next_agent="customer_conversation",
                summary="Blocked sensitive payment credential (card/OTP) in chat.",
                data={"approved": False, "policy_flag": "sensitive_payment", "masked_text": masked},
            )
        if intent == "no_promise":
            return AgentResult(
                agent=self.name,
                status="blocked",
                confidence=1.0,
                required_action="no_promise",
                next_agent="customer_conversation",
                summary="Policy guard: discounts/refunds/free delivery strictly disallowed.",
                data={"approved": False, "policy_flag": "no_promise", "masked_text": masked},
            )
        if intent == "close_politely":
            return AgentResult(
                agent=self.name,
                status="completed",
                confidence=1.0,
                required_action="close_politely",
                next_agent="human_escalation",
                summary="Abusive tone detected — polite close, zero write-back, escalate.",
                data={"approved": False, "policy_flag": "abusive_close", "masked_text": masked},
            )

        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=1.0,
            required_action="proceed",
            next_agent="resolution_strategy",
            summary="Safety checks passed (PII masked, policy compliant).",
            data={"approved": True, "policy_flag": None, "masked_text": masked},
        )


class ResolutionStrategyAgent(BaseAgent):
    name = "resolution_strategy"
    display_name = "Resolution Strategy Agent"
    responsibility = "Select valid recovery workflow based on intent and pending state."
    allowed_tools = ("select_workflow",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        intent = payload.get("intent", "unknown")
        has_pending = bool(payload.get("pending_action"))
        routing = {
            "address_update": ("address_validation", True),
            "reattempt": ("delivery_scheduling", True),
            "prepaid": ("payment_prepaid", True),
            "rto": ("customer_conversation", True),
            "confirm": ("tms_integration" if has_pending else "customer_conversation", False),
            "deny": ("customer_conversation", False),
            "redirect": ("customer_conversation", False),
        }
        next_agent, requires_confirm = routing.get(intent, ("customer_conversation", False))
        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=0.95,
            required_action=intent,
            requires_confirmation=requires_confirm,
            next_agent=next_agent,
            summary=f"Routed intent='{intent}' -> {next_agent} (confirm={requires_confirm}).",
            data={"strategy": intent, "next_agent": next_agent, "requires_confirmation": requires_confirm},
        )


class AddressValidationAgent(BaseAgent):
    name = "address_validation"
    display_name = "Address Validation Agent"
    responsibility = "Extract address fields and check pincode serviceability via TMS."
    allowed_tools = ("extract_address", "check_pincode")

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        text = payload.get("text", "")
        draft = dict(payload.get("draft_slots") or {})
        client: TMSClient = payload["tms_client"]
        extracted = extract_address_fields(text, draft=draft)

        if extracted.get("line1"):
            draft["line1"] = extracted["line1"]
        if extracted.get("landmark"):
            draft["landmark"] = extracted["landmark"]
        raw_pin = extracted.get("raw_pincode")

        if raw_pin is not None:
            pin_check = client.check_pincode(raw_pin)
            if not pin_check.get("serviceable"):
                return AgentResult(
                    agent=self.name,
                    status="waiting",
                    confidence=0.98,
                    required_action="invalid_pincode",
                    next_agent="customer_conversation",
                    summary=f"Rejected unserviceable/invalid pincode '{raw_pin}'.",
                    data={"draft": draft, "valid": False, "raw_pincode": raw_pin, "reason": "invalid_pincode"},
                )
            draft["pincode"] = pin_check.get("pincode", raw_pin)

        complete = bool(draft.get("line1") and draft.get("landmark") and draft.get("pincode"))
        return AgentResult(
            agent=self.name,
            status="completed" if complete else "waiting",
            confidence=0.97 if complete else 0.7,
            required_action="confirm_address" if complete else "ask_address",
            requires_confirmation=complete,
            next_agent="customer_conversation",
            summary=f"Address {'complete & serviceable' if complete else 'incomplete — requesting missing fields'}.",
            data={"draft": draft, "valid": complete, "raw_pincode": raw_pin},
        )


class DeliverySchedulingAgent(BaseAgent):
    name = "delivery_scheduling"
    display_name = "Delivery Scheduling Agent"
    responsibility = "Resolve IST delivery window (today..+3 days, no Sundays) and slots."
    allowed_tools = ("resolve_date", "validate_slot")

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        text = payload.get("text", "")
        draft = dict(payload.get("draft_slots") or {})
        day_offset = payload.get("day_offset")
        if day_offset is None:
            day_offset = parse_day_offset(text)
        slot = payload.get("slot") or parse_slot(text)

        if day_offset is not None:
            draft["day_offset"] = day_offset
            draft["date"] = resolve_day_offset_date(day_offset)
        if slot is not None:
            draft["slot"] = slot

        complete = bool(draft.get("date") and draft.get("slot"))
        return AgentResult(
            agent=self.name,
            status="completed" if complete else "waiting",
            confidence=0.96 if complete else 0.65,
            required_action="confirm_reattempt" if complete else "ask_slot",
            requires_confirmation=complete,
            next_agent="customer_conversation",
            summary=f"Schedule {'ready: ' + str(draft.get('date')) + ' ' + str(draft.get('slot')) if complete else 'incomplete — asking slot/date'}.",
            data={"draft": draft, "complete": complete, "allowed_dates": valid_reattempt_dates()},
        )


class PaymentPrepaidAgent(BaseAgent):
    name = "payment_prepaid"
    display_name = "Payment & Prepaid Agent"
    responsibility = "Prepare safe prepaid conversion flow without collecting credentials."
    allowed_tools = ("check_sensitive_payment",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=0.95,
            required_action="confirm_prepaid",
            requires_confirmation=True,
            next_agent="customer_conversation",
            summary="Prepared prepaid link workflow (awaiting customer confirmation; no card/OTP collected).",
            data={"mode": "prepaid", "requires_verification": True},
        )


class CustomerConversationAgent(BaseAgent):
    name = "customer_conversation"
    display_name = "Customer Conversation Agent"
    responsibility = "Generate localized customer responses across EN/HI/Hinglish/TA."
    allowed_tools = ("render_template",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        mode = payload.get("mode", "template")
        lang = payload.get("language", "en")
        if mode == "opening":
            text = format_opening_message(payload.get("shipment_ctx", {}), lang)
        else:
            text = render_template(payload["template_key"], lang, **payload.get("template_kwargs", {}))
        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=0.98,
            next_agent=None,
            summary=f"Generated {lang} response ({payload.get('template_key', mode)}).",
            data={"text": text, "language": lang},
        )


class TMSIntegrationAgent(BaseAgent):
    name = "tms_integration"
    display_name = "TMS Integration Agent"
    responsibility = "Execute idempotent TMS write-backs with retries and timeout checks."
    allowed_tools = ("tms_writeback", "check_pincode")

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        res = execute_writeback(
            shipment=payload["shipment"],
            conversation_id=payload.get("conversation_id"),
            resolution_type=payload["action"],
            payload=payload.get("action_payload", {}),
            customer_confirmed=True,
            tms_client=payload.get("tms_client"),
        )
        ok = res.tms_writeback_status == "success"
        return AgentResult(
            agent=self.name,
            status="completed" if ok else "failed",
            confidence=1.0 if ok else 0.0,
            next_agent="customer_conversation" if ok else "human_escalation",
            summary=f"TMS {payload['action']} write-back: {res.tms_writeback_status} (key={res.idempotency_key}).",
            data={"resolution_id": res.id, "tms_writeback_status": res.tms_writeback_status, "idempotency_key": res.idempotency_key},
            error=res.last_error,
        )


class ReminderAgent(BaseAgent):
    name = "reminder"
    display_name = "Reminder Agent"
    responsibility = "Enforce single-reminder policy on inactive conversations."
    allowed_tools = ("check_reminder_policy",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        reminder_count = int(payload.get("reminder_count", 0))
        is_opted_out = bool(payload.get("is_opted_out", False))
        status = payload.get("conversation_status", "active")
        if is_opted_out:
            return AgentResult(agent=self.name, status="blocked", summary="Opted out — reminder suppressed.", data={"allow": False, "reason": "opted_out"})
        if status in ("resolved", "opted_out", "closed"):
            return AgentResult(agent=self.name, status="blocked", summary=f"Conversation {status} — reminder skipped.", data={"allow": False, "reason": f"status_{status}"})
        if reminder_count >= 1:
            return AgentResult(agent=self.name, status="escalated", next_agent="human_escalation", summary="Max 1 reminder reached — escalating to ops.", data={"allow": False, "escalate": True, "reason": "max_reminders_reached"})
        return AgentResult(agent=self.name, status="completed", next_agent="customer_conversation", summary="Single reminder permitted (1/1).", data={"allow": True})


class HumanEscalationAgent(BaseAgent):
    name = "human_escalation"
    display_name = "Human Escalation Agent"
    responsibility = "Route abusive, no-reply, disputed, or failed-write cases to ops desk."
    allowed_tools = ("create_notification",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        reason = payload.get("reason", "Manual review required")
        return AgentResult(
            agent=self.name,
            status="escalated",
            confidence=1.0,
            next_agent=None,
            summary=f"Escalated to human ops queue: {reason}",
            data={"escalated": True, "reason": reason},
        )


class ShipmentAssignmentAgent(BaseAgent):
    name = "shipment_assignment"
    display_name = "Shipment Assignment Agent"
    responsibility = "Select optimal active delivery agent based on workload and priority."
    allowed_tools = ("assign_shipment", "check_agent_load")

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        candidates = payload.get("candidates") or []
        active = [c for c in candidates if c.get("is_active", True)]
        if not active:
            return AgentResult(
                agent=self.name,
                status="waiting",
                confidence=0.0,
                next_agent="human_escalation",
                summary="No active delivery agents available for assignment.",
                data={"assigned": False, "reason": "no_active_agents"},
            )
        # Pick lowest active workload deterministically
        chosen = sorted(active, key=lambda c: (int(c.get("active_count", 0)), int(c.get("id", 0))))[0]
        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=0.95,
            next_agent="route_optimization",
            summary=f"Selected agent {chosen.get('name')} (active load={chosen.get('active_count', 0)}).",
            data={"assigned": True, "agent_user_id": chosen.get("id"), "agent_name": chosen.get("name")},
        )


class RouteOptimizationAgent(BaseAgent):
    name = "route_optimization"
    display_name = "Route Optimization Agent"
    responsibility = "Cluster deliveries by city/pincode zone (no fabricated GPS paths)."
    allowed_tools = ("group_by_zone",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        stops = payload.get("stops") or []
        ordered = sorted(stops, key=lambda s: (str(s.get("city", "")), str(s.get("pincode", ""))))
        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=0.9,
            next_agent="notification",
            summary=f"Grouped {len(ordered)} stop(s) by city/pincode zone.",
            data={"ordered_awbs": [s.get("awb") for s in ordered], "grouping": "city_pincode_zone"},
        )


class SLAPriorityAgent(BaseAgent):
    name = "sla_priority"
    display_name = "SLA & Priority Agent"
    responsibility = "Score shipment urgency from attempt count, COD amount, and NDR reason."
    allowed_tools = ("compute_priority",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        attempt_no = int(payload.get("attempt_no", 1))
        cod = int(payload.get("cod_amount", 0))
        reason = str(payload.get("ndr_reason", ""))
        score = attempt_no * 30 + (20 if cod >= 1000 else 0) + (20 if reason in ("ADDRESS_ISSUE", "CUSTOMER_REFUSED") else 0)
        tier = "urgent" if score >= 80 else ("high" if score >= 50 else "normal")
        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=1.0,
            next_agent="shipment_assignment",
            summary=f"SLA priority={tier} (score={score}).",
            data={"priority": tier, "score": score},
        )


class QualityAssuranceAgent(BaseAgent):
    name = "quality_assurance"
    display_name = "Quality Assurance Agent"
    responsibility = "Verify customer confirmation and TMS sync before marking case resolved."
    allowed_tools = ("verify_resolution",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        confirmed = bool(payload.get("customer_confirmed", False))
        synced = payload.get("tms_writeback_status") == "success"
        ok = confirmed and synced
        return AgentResult(
            agent=self.name,
            status="completed" if ok else "waiting",
            confidence=1.0,
            next_agent="notification" if ok else "human_escalation",
            summary=f"QA {'passed' if ok else 'flagged'} (confirmed={confirmed}, tms_synced={synced}).",
            data={"qa_passed": ok, "customer_confirmed": confirmed, "tms_synced": synced},
        )


class NotificationAgent(BaseAgent):
    name = "notification"
    display_name = "Notification Agent"
    responsibility = "Prepare structured operational notifications for desk and agents."
    allowed_tools = ("create_notification",)

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        msg = payload.get("message", "Operational update recorded")
        return AgentResult(
            agent=self.name,
            status="completed",
            confidence=1.0,
            next_agent=None,
            summary=f"Notification queued: {msg[:120]}",
            data={"dispatched": True, "message": msg},
        )


def create_all_agents(tool_registry: ToolRegistry | None = None) -> dict[str, BaseAgent]:
    reg = tool_registry or ToolRegistry()
    instances = [
        NDRDetectionAgent(reg),
        LanguageIntelligenceAgent(reg),
        IntentDetectionAgent(reg),
        CustomerConversationAgent(reg),
        ResolutionStrategyAgent(reg),
        AddressValidationAgent(reg),
        DeliverySchedulingAgent(reg),
        PaymentPrepaidAgent(reg),
        SafetyPolicyAgent(reg),
        TMSIntegrationAgent(reg),
        ReminderAgent(reg),
        HumanEscalationAgent(reg),
        ShipmentAssignmentAgent(reg),
        RouteOptimizationAgent(reg),
        SLAPriorityAgent(reg),
        QualityAssuranceAgent(reg),
        NotificationAgent(reg),
    ]
    return {a.name: a for a in instances}
