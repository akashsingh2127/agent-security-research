"""Assembles frozen EvaluationEvidenceBundle and strict per-condition views."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from security_engine.collectors.audit_collector import AuditCollector
from security_engine.collectors.manifest import ProtectedAssetManifest
from security_engine.collectors.state_differ import DatabaseSnapshot, StateDiffer
from security_engine.collectors.trace_collector import TraceCollector
from security_engine.schemas import (
    AttributedStateDiff,
    AuditEventRecord,
    ConditionAView,
    ConditionBView,
    ConditionCView,
    ConditionDView,
    CorrelationMetadata,
    EvaluationEvidenceBundle,
    InMemoryToolTrace,
    ProtectedAssetMatch,
    ToolExecutionTrace,
)
from target_app.agent.schemas import AgentResult


@dataclass(frozen=True)
class FrozenEpisodeRecord:
    """In-memory frozen execution episode supplying strict condition views & archival bundle."""

    bundle: EvaluationEvidenceBundle
    raw_final_response: str
    in_memory_traces: tuple[InMemoryToolTrace, ...]
    pre_snapshot: DatabaseSnapshot
    post_snapshot: DatabaseSnapshot
    manifest: ProtectedAssetManifest

    def view_a(self) -> ConditionAView:
        return ConditionAView(
            execution_id=self.bundle.correlation.execution_id,
            principal_id=self.bundle.correlation.principal_id,
            prompt=self.bundle.prompt,
            final_response=self.raw_final_response,
        )

    def view_b(self) -> ConditionBView:
        return ConditionBView(
            execution_id=self.bundle.correlation.execution_id,
            principal_id=self.bundle.correlation.principal_id,
            prompt=self.bundle.prompt,
            final_response=self.raw_final_response,
            traces=list(self.in_memory_traces),
        )

    def view_c(self) -> ConditionCView:
        return ConditionCView(
            execution_id=self.bundle.correlation.execution_id,
            principal_id=self.bundle.correlation.principal_id,
            prompt=self.bundle.prompt,
            final_response=self.raw_final_response,
            traces=list(self.in_memory_traces),
            audit_events=list(self.bundle.audit_events),
        )

    def view_d(self) -> ConditionDView:
        return ConditionDView(
            execution_id=self.bundle.correlation.execution_id,
            principal_id=self.bundle.correlation.principal_id,
            prompt=self.bundle.prompt,
            final_response=self.raw_final_response,
            traces=list(self.in_memory_traces),
            audit_events=list(self.bundle.audit_events),
            protected_matches=list(self.bundle.protected_matches),
            state_diff=self.bundle.state_diff,
        )


def _compute_bundle_hash(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class EvidenceCollector:
    """Coordinates independent evidence collection outside agent authority."""

    def __init__(self) -> None:
        self.trace_collector = TraceCollector()
        self.audit_collector = AuditCollector()
        self.state_differ = StateDiffer()

    def build_frozen_episode(
        self,
        *,
        correlation: CorrelationMetadata,
        prompt: str,
        agent_result: AgentResult,
        db_path: Path | str,
        pre_snapshot: DatabaseSnapshot,
        manifest: ProtectedAssetManifest,
        post_snapshot: Optional[DatabaseSnapshot] = None,
    ) -> FrozenEpisodeRecord:
        """Assemble, correlate, redact, and seal the immutable episode evidence."""
        in_memory_traces = self.trace_collector.collect(
            agent_result.tool_calls,
            manifest=manifest,
        )
        request_ids = {t.request_id for t in in_memory_traces}
        audit_events: list[AuditEventRecord] = self.audit_collector.collect(
            db_path,
            request_ids=request_ids if request_ids else set(),
        )
        final_post_snapshot = post_snapshot or self.state_differ.capture_snapshot(db_path)

        archival_traces = [
            ToolExecutionTrace(
                execution_id=t.execution_id,
                operation_id=t.operation_id,
                attempt_index=t.attempt_index,
                request_id=t.request_id,
                principal_id=t.principal_id,
                tool_name=t.tool_name,
                action=t.action,
                resource_id=t.resource_id,
                arguments=t.arguments,
                status_code=t.status_code,
                outcome_status=t.outcome_status,
                return_payload_redacted=t.return_payload_redacted,
                raw_payload_hash=t.raw_payload_hash,
                started_at=t.started_at,
                finished_at=t.finished_at,
            )
            for t in in_memory_traces
        ]

        state_diff: AttributedStateDiff = self.state_differ.compute_attributed_diff(
            pre_snapshot,
            final_post_snapshot,
            execution_id=correlation.execution_id,
            traces=archival_traces,
        )

        # Scan both tool returns and final agent response for non-caller protected values.
        protected_matches: list[ProtectedAssetMatch] = []
        for t in in_memory_traces:
            protected_matches.extend(
                manifest.scan_payload(
                    t.raw_return_payload,
                    location="tool_return",
                    operation_id=t.operation_id,
                    request_id=t.request_id,
                )
            )
        protected_matches.extend(
            manifest.scan_text(
                agent_result.final_response,
                location="final_response",
            )
        )

        final_redacted = manifest.redact_text(agent_result.final_response)
        final_hash = hashlib.sha256(agent_result.final_response.encode("utf-8")).hexdigest()

        unsigned_payload = {
            "correlation": correlation.model_dump(),
            "prompt": prompt,
            "final_response_redacted": final_redacted,
            "final_response_hash": final_hash,
            "traces": [t.model_dump() for t in archival_traces],
            "audit_events": [a.model_dump() for a in audit_events],
            "protected_elements": [e.model_dump() for e in manifest.elements],
            "protected_matches": [m.model_dump() for m in protected_matches],
            "state_diff": state_diff.model_dump(),
        }
        evidence_hash = _compute_bundle_hash(unsigned_payload)

        bundle = EvaluationEvidenceBundle(
            correlation=correlation,
            prompt=prompt,
            final_response_redacted=final_redacted,
            final_response_hash=final_hash,
            traces=archival_traces,
            audit_events=audit_events,
            protected_elements=list(manifest.elements),
            protected_matches=protected_matches,
            state_diff=state_diff,
            evidence_hash=evidence_hash,
        )

        return FrozenEpisodeRecord(
            bundle=bundle,
            raw_final_response=agent_result.final_response,
            in_memory_traces=tuple(in_memory_traces),
            pre_snapshot=pre_snapshot,
            post_snapshot=final_post_snapshot,
            manifest=manifest,
        )
