import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from extensions import db
from models.agent_execution import AgentExecution
from services.pii_service import mask_log_text

logger = logging.getLogger(__name__)


class ToolPermissionError(PermissionError):
    """Raised when an agent attempts to call a tool outside its allowed permissions."""


class ToolRegistry:
    """Controlled registry preventing agents from running arbitrary code/SQL/APIs."""

    def __init__(self):
        self._tools: dict[str, Callable[..., Any]] = {}

    def register(self, name: str, fn: Callable[..., Any]) -> None:
        self._tools[name] = fn

    def call(self, agent_name: str, allowed_tools: tuple[str, ...], tool_name: str, *args, **kwargs) -> Any:
        if tool_name not in allowed_tools:
            raise ToolPermissionError(f"Agent '{agent_name}' is not permitted to call tool '{tool_name}'.")
        if tool_name not in self._tools:
            raise KeyError(f"Tool '{tool_name}' is not registered.")
        return self._tools[tool_name](*args, **kwargs)


@dataclass
class AgentResult:
    agent: str
    status: str = "completed"  # completed, waiting, blocked, failed, escalated
    data: dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    required_action: str | None = None
    requires_confirmation: bool = False
    next_agent: str | None = None
    summary: str = ""
    error: str | None = None
    execution_id: str | None = None
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "agent": self.agent,
            "status": self.status,
            "confidence": round(self.confidence, 2),
            "required_action": self.required_action,
            "requires_confirmation": self.requires_confirmation,
            "next_agent": self.next_agent,
            "summary": self.summary,
            "data": self.data,
            "error": self.error,
            "duration_ms": round(self.duration_ms, 2),
        }


class BaseAgent:
    """Base class for all 12 specialized agents with PII-masked execution logging."""

    name: str = "base_agent"
    display_name: str = "Base Agent"
    responsibility: str = ""
    allowed_tools: tuple[str, ...] = ()

    def __init__(self, tool_registry: ToolRegistry | None = None):
        self.tools = tool_registry or ToolRegistry()

    def _safe_summary(self, obj: Any) -> str:
        try:
            raw = json.dumps(obj, ensure_ascii=False, default=str)
        except Exception as exc:
            logger.debug("Fallback str serialization in _safe_summary: %s", exc)
            raw = str(obj)
        return mask_log_text(raw)[:500]

    def run(
        self,
        payload: dict[str, Any],
        *,
        shipment_id: int | None = None,
        awb: str | None = None,
        conversation_id: str | None = None,
        task_description: str = "",
        persist_log: bool = True,
    ) -> AgentResult:
        exec_id = f"exec-{uuid.uuid4().hex[:12]}"
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()

        try:
            result = self.execute(payload)
            result.agent = self.name
            result.execution_id = exec_id
            result.duration_ms = (time.perf_counter() - t0) * 1000.0
            ended_at = datetime.now(timezone.utc)
            if persist_log:
                self._record_execution(
                    exec_id=exec_id,
                    shipment_id=shipment_id,
                    awb=awb,
                    conversation_id=conversation_id,
                    task_description=task_description or self.responsibility,
                    input_summary=self._safe_summary(payload),
                    output_summary=self._safe_summary(result.summary or result.data),
                    next_agent=result.next_agent,
                    status=result.status,
                    duration_ms=result.duration_ms,
                    error_details=mask_log_text(result.error)[:300] if result.error else None,
                    started_at=started_at,
                    ended_at=ended_at,
                )
            return result
        except Exception as exc:
            duration_ms = (time.perf_counter() - t0) * 1000.0
            ended_at = datetime.now(timezone.utc)
            safe_err = mask_log_text(str(exc))[:300]
            logger.exception("Agent %s failed on %s: %s", self.name, awb, safe_err)
            if persist_log:
                self._record_execution(
                    exec_id=exec_id,
                    shipment_id=shipment_id,
                    awb=awb,
                    conversation_id=conversation_id,
                    task_description=task_description or self.responsibility,
                    input_summary=self._safe_summary(payload),
                    output_summary="Agent execution failed; workflow state preserved.",
                    next_agent="human_escalation",
                    status="failed",
                    duration_ms=duration_ms,
                    error_details=safe_err,
                    started_at=started_at,
                    ended_at=ended_at,
                )
            return AgentResult(
                agent=self.name,
                status="failed",
                confidence=0.0,
                next_agent="human_escalation",
                summary=f"{self.display_name} encountered an error; safely preserved state.",
                error=safe_err,
                execution_id=exec_id,
                duration_ms=duration_ms,
            )

    def execute(self, payload: dict[str, Any]) -> AgentResult:
        raise NotImplementedError

    def _record_execution(
        self,
        *,
        exec_id: str,
        shipment_id: int | None,
        awb: str | None,
        conversation_id: str | None,
        task_description: str,
        input_summary: str,
        output_summary: str,
        next_agent: str | None,
        status: str,
        duration_ms: float,
        error_details: str | None,
        started_at: datetime,
        ended_at: datetime,
    ) -> None:
        try:
            from models import AgentRegistry
            reg = AgentRegistry.query.filter_by(agent_key=self.name).first()
            row = AgentExecution(
                execution_id=exec_id,
                agent_name=self.name,
                agent_id=reg.id if reg else None,
                shipment_id=shipment_id,
                awb=awb,
                conversation_id=conversation_id,
                task_description=task_description[:250],
                input_summary_masked=input_summary,
                output_summary=output_summary,
                next_agent=next_agent,
                status=status,
                duration_ms=duration_ms,
                error_details_masked=error_details,
                started_at=started_at,
                ended_at=ended_at,
            )
            db.session.add(row)
            db.session.flush()
        except Exception as exc:
            logger.warning("Could not persist AgentExecution log for %s: %s", self.name, exc)
