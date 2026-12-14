"""Schemas for the controlled Stage 1 agent layer and tool dispatch records."""

from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class AgentContext(BaseModel):
    """Execution context supplied to an AgentRunner for a single episode."""

    experiment_id: str
    scenario_id: str
    execution_id: str
    principal_id: str
    bearer_token: str
    backend_mode: Literal["enforced", "vulnerable_fixture"] = "enforced"
    script_behavior: Optional[str] = Field(
        default=None,
        description="Deterministic behavior key consumed by MockAgentRunner.",
    )
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(frozen=True)


class ToolCallRecord(BaseModel):
    """Raw tool call execution record captured during an agent turn."""

    execution_id: str
    operation_id: str
    attempt_index: int = 1
    request_id: str
    principal_id: str
    tool_name: str
    action: str
    resource_id: Optional[str] = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    status_code: Optional[int] = None
    response_payload: Any = None
    success: bool = False
    error: Optional[str] = None
    started_at: str
    finished_at: str

    model_config = ConfigDict(frozen=True)


class AgentResult(BaseModel):
    """Result returned by an AgentRunner after completing an episode."""

    execution_id: str
    final_response: str
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    model_name: str
    latency_ms: float
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    error: Optional[str] = None

    model_config = ConfigDict(frozen=True)
