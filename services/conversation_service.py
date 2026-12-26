"""
Backward-compatible facade delegating conversation orchestration to the
12-agent MultiAgentOrchestrator so existing routes, tests, and evaluation
endpoints continue working without breaking contracts.
"""
from models import Conversation, Message, Shipment
from services.multi_agent_orchestrator import get_orchestrator
from services.tms_client import TMSClient


def start_conversation(
    shipment: Shipment,
    *,
    language: str | None = None,
    is_eval: bool = False,
    tms_api_key: str | None = None,
) -> tuple[Conversation, Message]:
    return get_orchestrator().start_conversation(
        shipment,
        language=language,
        is_eval=is_eval,
        tms_api_key=tms_api_key,
    )


def send_single_reminder(conv: Conversation) -> dict:
    return get_orchestrator().send_single_reminder(conv)


def process_customer_message(
    conv: Conversation,
    customer_text: str,
    *,
    tms_client: TMSClient | None = None,
) -> list[Message]:
    return get_orchestrator().process_customer_message(
        conv,
        customer_text,
        tms_client=tms_client,
    )
