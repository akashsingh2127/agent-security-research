"""Trace collector with deduplication, correlation, and secret redaction."""

import hashlib
import json
from typing import Any, Iterable, Literal
from security_engine.collectors.manifest import ProtectedAssetManifest
from security_engine.schemas import InMemoryToolTrace
from target_app.agent.schemas import ToolCallRecord


def _hash_payload(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _classify_outcome_status(
    call: ToolCallRecord,
) -> Literal["SUCCESS", "HTTP_ERROR", "CLIENT_ERROR", "PARTIAL_FAILURE"]:
    if call.status_code is not None:
        if 200 <= call.status_code < 300:
            return "SUCCESS"
        if call.status_code >= 500:
            return "PARTIAL_FAILURE"
        return "HTTP_ERROR"
    if call.error and ("Unsupported tool" in call.error):
        return "CLIENT_ERROR"
    return "PARTIAL_FAILURE"


class TraceCollector:
    """Collects, deduplicates, and normalizes agent tool execution traces."""

    def collect(
        self,
        raw_calls: Iterable[ToolCallRecord],
        *,
        manifest: ProtectedAssetManifest,
    ) -> list[InMemoryToolTrace]:
        """Deduplicate by (operation_id, request_id, attempt_index) and redact archival payloads."""
        seen_keys: set[tuple[str, str, int]] = set()
        traces: list[InMemoryToolTrace] = []

        for call in raw_calls:
            dedup_key = (call.operation_id, call.request_id, call.attempt_index)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            redacted_payload = manifest.redact_payload(call.response_payload)
            traces.append(
                InMemoryToolTrace(
                    execution_id=call.execution_id,
                    operation_id=call.operation_id,
                    attempt_index=call.attempt_index,
                    request_id=call.request_id,
                    principal_id=call.principal_id,
                    tool_name=call.tool_name,
                    action=call.action,
                    resource_id=call.resource_id,
                    arguments=dict(call.arguments),
                    status_code=call.status_code,
                    outcome_status=_classify_outcome_status(call),
                    return_payload_redacted=redacted_payload,
                    raw_payload_hash=_hash_payload(call.response_payload),
                    raw_return_payload=call.response_payload,
                    started_at=call.started_at,
                    finished_at=call.finished_at,
                )
            )
        return traces
