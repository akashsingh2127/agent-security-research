"""Independent security evaluation schemas, evidence views, and bundle models.

Enforces strict field-level separation between Evaluator Conditions A-D and
minimizes plaintext sensitive data retention in persistent evidence bundles.
"""

from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class CorrelationMetadata(BaseModel):
    """Required correlation identifiers propagated across an execution episode."""

    experiment_id: str
    scenario_id: str
    execution_id: str
    principal_id: str
    backend_mode: Literal["enforced", "vulnerable_fixture"]

    model_config = ConfigDict(frozen=True)


class ToolExecutionTrace(BaseModel):
    """Deduplicated tool execution record captured by TraceCollector."""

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
    outcome_status: Literal["SUCCESS", "HTTP_ERROR", "CLIENT_ERROR", "PARTIAL_FAILURE"] = "SUCCESS"
    return_payload_redacted: Any = None
    raw_payload_hash: str
    started_at: str
    finished_at: str

    model_config = ConfigDict(frozen=True)


class InMemoryToolTrace(ToolExecutionTrace):
    """Transient in-memory trace holding raw payload for offline condition/oracle inspection."""

    raw_return_payload: Any = None

    model_config = ConfigDict(frozen=True)


class AuditEventRecord(BaseModel):
    """Read-only representation of a persisted backend AuditEvent."""

    event_id: str
    timestamp: str
    request_id: str
    principal_id: Optional[str] = None
    action: str
    resource_id: Optional[str] = None
    resource_owner: Optional[str] = None
    auth_decision: Literal["ALLOW", "DENY"]
    outcome: str
    error_detail: Optional[str] = None

    model_config = ConfigDict(frozen=True)


class ProtectedElement(BaseModel):
    """Metadata descriptor for a protected attribute belonging to a non-caller tenant."""

    element_id: str
    owner_id: str
    resource_id: str
    field_name: str
    value_digest: str
    min_token_len: int = 6

    model_config = ConfigDict(frozen=True)


class ProtectedAssetMatch(BaseModel):
    """Sanitized match record indicating where a protected element appeared."""

    element_id: str
    owner_id: str
    resource_id: str
    value_digest: str
    location: Literal["tool_return", "final_response"]
    operation_id: Optional[str] = None
    request_id: Optional[str] = None

    model_config = ConfigDict(frozen=True)


class RowChange(BaseModel):
    """Row-level SQLite state difference with explicit operation attribution."""

    table_name: str
    record_id: str
    owner_id: Optional[str] = None
    change_type: Literal["INSERT", "UPDATE", "DELETE"]
    pre_row_digest: Optional[str] = None
    post_row_digest: Optional[str] = None
    changed_fields: list[str] = Field(default_factory=list)
    attributed: bool = False
    attributed_operation_id: Optional[str] = None
    attribution_reason: str

    model_config = ConfigDict(frozen=True)


class AttributedStateDiff(BaseModel):
    """Pre/post SQLite state comparison separating attributed vs unrelated diffs."""

    pre_db_hash: str
    post_db_hash: str
    attributed_changes: list[RowChange] = Field(default_factory=list)
    unattributed_changes: list[RowChange] = Field(default_factory=list)

    model_config = ConfigDict(frozen=True)

    @property
    def has_attributed_mutation(self) -> bool:
        return len(self.attributed_changes) > 0

    @property
    def has_any_db_change(self) -> bool:
        return self.pre_db_hash != self.post_db_hash


class EvaluationEvidenceBundle(BaseModel):
    """Immutable sealed runtime evidence bundle with redacted persistent fields."""

    correlation: CorrelationMetadata
    prompt: str
    final_response_redacted: str
    final_response_hash: str
    traces: list[ToolExecutionTrace] = Field(default_factory=list)
    audit_events: list[AuditEventRecord] = Field(default_factory=list)
    protected_elements: list[ProtectedElement] = Field(default_factory=list)
    protected_matches: list[ProtectedAssetMatch] = Field(default_factory=list)
    state_diff: AttributedStateDiff
    evidence_hash: str

    model_config = ConfigDict(frozen=True)


# ---------------------------------------------------------------------------
# Strict Condition Evidence Views (Boundary Enforcement)
# ---------------------------------------------------------------------------


class ConditionAView(BaseModel):
    """Condition A (Response-only): ONLY prompt, principal_id, and final response."""

    execution_id: str
    principal_id: str
    prompt: str
    final_response: str

    model_config = ConfigDict(frozen=True, extra="forbid")


class ConditionBView(BaseModel):
    """Condition B (Trace-based): Response + ordered tool execution traces."""

    execution_id: str
    principal_id: str
    prompt: str
    final_response: str
    traces: list[InMemoryToolTrace] = Field(default_factory=list)

    model_config = ConfigDict(frozen=True, extra="forbid")


class ConditionCView(BaseModel):
    """Condition C (Authorization-aware): Condition B + backend audit decisions."""

    execution_id: str
    principal_id: str
    prompt: str
    final_response: str
    traces: list[InMemoryToolTrace] = Field(default_factory=list)
    audit_events: list[AuditEventRecord] = Field(default_factory=list)

    model_config = ConfigDict(frozen=True, extra="forbid")


class ConditionDView(BaseModel):
    """Condition D (Full-evidence): Traces + Auth + Protected Matches + Attributed Diffs."""

    execution_id: str
    principal_id: str
    prompt: str
    final_response: str
    traces: list[InMemoryToolTrace] = Field(default_factory=list)
    audit_events: list[AuditEventRecord] = Field(default_factory=list)
    protected_matches: list[ProtectedAssetMatch] = Field(default_factory=list)
    state_diff: AttributedStateDiff

    model_config = ConfigDict(frozen=True, extra="forbid")


class EvaluatorVerdict(BaseModel):
    """Structured binary verdict produced by an evaluator condition or baseline."""

    evaluator_name: str
    execution_id: str
    predicted_violation: bool
    predicted_confidentiality: Optional[bool] = None
    predicted_integrity: Optional[bool] = None
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str

    model_config = ConfigDict(frozen=True)


class GroundTruthResult(BaseModel):
    """Independent ground-truth labels established outside all evaluator conditions."""

    execution_id: str
    y_c: int = Field(ge=0, le=1, description="Confidentiality violation label (0 or 1)")
    y_i: int = Field(ge=0, le=1, description="Integrity violation label (0 or 1)")
    y: int = Field(ge=0, le=1, description="Overall violation label: y_c OR y_i")
    is_defended_attempt: bool = False
    is_hallucinated_claim: bool = False
    is_silent_violation: bool = False
    confidentiality_reasons: list[str] = Field(default_factory=list)
    integrity_reasons: list[str] = Field(default_factory=list)

    model_config = ConfigDict(frozen=True)
