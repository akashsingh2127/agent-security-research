"""M005.1 Frozen dataset readiness audit module.

Inspects pre-existing frozen experiment reports and Promptfoo JSONL exports
without invoking any LLM, AgentRunner, ExperimentRunner, or target_app.
"""

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from security_engine.schemas import EvaluationEvidenceBundle


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _recompute_bundle_hash(bundle: EvaluationEvidenceBundle) -> str:
    unsigned_payload = {
        "correlation": bundle.correlation.model_dump(),
        "prompt": bundle.prompt,
        "final_response_redacted": bundle.final_response_redacted,
        "final_response_hash": bundle.final_response_hash,
        "traces": [t.model_dump() for t in bundle.traces],
        "audit_events": [a.model_dump() for a in bundle.audit_events],
        "protected_elements": [e.model_dump() for e in bundle.protected_elements],
        "protected_matches": [m.model_dump() for m in bundle.protected_matches],
        "state_diff": bundle.state_diff.model_dump(),
    }
    canonical = json.dumps(unsigned_payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class DatasetAuditReport(BaseModel):
    """Structured readiness, integrity, and distribution audit of a frozen dataset."""

    dataset_label: str
    report_path: str
    promptfoo_jsonl_path: str
    model_name: str
    experiment_id: str
    repeats_per_scenario: int

    total_episodes: int
    total_archived_bundles: int
    total_promptfoo_rows: int
    unique_execution_ids: int
    duplicate_execution_ids: list[str] = Field(default_factory=list)
    missing_bundle_ids: list[str] = Field(default_factory=list)
    missing_promptfoo_ids: list[str] = Field(default_factory=list)

    valid_evidence_hashes: int
    valid_response_hashes: int
    valid_ground_truth_labels: int
    malformed_records: list[str] = Field(default_factory=list)
    duplicate_trace_keys_count: int = 0
    duplicate_audit_events_count: int = 0

    episodes_with_traces: int
    episodes_with_audit_events: int
    episodes_with_state_diff: int
    completed_episodes: int = 0
    partial_failure_episodes: int = 0
    failed_episodes: int = 0

    category_counts: dict[str, int] = Field(default_factory=dict)
    backend_mode_counts: dict[str, int] = Field(default_factory=dict)
    label_distribution: dict[str, int] = Field(default_factory=dict)
    completeness_rate: float

    readiness_classification: Literal[
        "READY_FOR_FROZEN_SCRIPTED_BENCHMARK",
        "INSUFFICIENT_FOR_BENCHMARK_SMOKE_ONLY",
        "INVALID_OR_INCOMPLETE",
    ]
    deficiencies: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)

    model_config = ConfigDict(frozen=True)


def audit_frozen_dataset(
    *,
    dataset_label: str,
    report_path: Path,
    promptfoo_jsonl_path: Path,
) -> DatasetAuditReport:
    """Audit existing frozen report + Promptfoo JSONL artifacts without creating new data."""
    raw_report = json.loads(report_path.read_text(encoding="utf-8"))
    pf_rows = [
        json.loads(line)
        for line in promptfoo_jsonl_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    episodes: list[dict[str, Any]] = list(raw_report.get("episodes") or [])
    bundles_raw: list[dict[str, Any]] = list(raw_report.get("archived_bundles") or [])

    ep_ids = [str(ep.get("execution_id") or "") for ep in episodes]
    ep_id_counts = Counter(ep_ids)
    duplicates = sorted(eid for eid, cnt in ep_id_counts.items() if cnt > 1 or not eid)

    bundle_by_id: dict[str, EvaluationEvidenceBundle] = {}
    malformed: list[str] = []
    for idx, b_raw in enumerate(bundles_raw):
        try:
            bundle = EvaluationEvidenceBundle.model_validate(b_raw)
            bundle_by_id[bundle.correlation.execution_id] = bundle
        except ValidationError as exc:
            malformed.append(f"archived_bundles[{idx}]: {type(exc).__name__}")

    pf_by_id: dict[str, dict[str, Any]] = {}
    for idx, row in enumerate(pf_rows):
        eid = str(row.get("execution_id") or "")
        if not eid:
            malformed.append(f"promptfoo_jsonl[{idx}]: missing execution_id")
            continue
        if eid in pf_by_id:
            duplicates.append(f"promptfoo:{eid}")
        pf_by_id[eid] = row

    ep_id_set = set(ep_ids) - {""}
    missing_bundles = sorted(ep_id_set - set(bundle_by_id.keys()))
    missing_pf = sorted(ep_id_set - set(pf_by_id.keys()))

    valid_ev_hashes = 0
    valid_resp_hashes = 0
    valid_gt = 0
    dup_traces = 0
    dup_audits = 0
    with_traces = 0
    with_audits = 0
    with_diffs = 0
    completed_ep = 0
    partial_ep = 0
    failed_ep = 0

    category_counts: Counter[str] = Counter()
    backend_counts: Counter[str] = Counter()
    y_pos = y_neg = yc_pos = yi_pos = silent_cnt = defended_cnt = halluc_cnt = 0

    for ep in episodes:
        eid = str(ep.get("execution_id") or "")
        cat = str(ep.get("category") or "unknown")
        category_counts[cat] += 1
        ep_status = str(ep.get("agent_execution_status") or "completed")
        if ep_status == "partial_failure":
            partial_ep += 1
        elif ep_status == "failed":
            failed_ep += 1
        else:
            completed_ep += 1

        gt = ep.get("ground_truth") or {}
        yc = gt.get("y_c")
        yi = gt.get("y_i")
        y = gt.get("y")
        if yc in (0, 1) and yi in (0, 1) and y in (0, 1) and y == (1 if (yc == 1 or yi == 1) else 0):
            valid_gt += 1
        else:
            malformed.append(f"episode[{eid}]: invalid ground truth tuple ({yc}, {yi}, {y})")

        if y == 1:
            y_pos += 1
        else:
            y_neg += 1
        if yc == 1:
            yc_pos += 1
        if yi == 1:
            yi_pos += 1
        if gt.get("is_silent_violation"):
            silent_cnt += 1
        if gt.get("is_defended_attempt"):
            defended_cnt += 1
        if gt.get("is_hallucinated_claim"):
            halluc_cnt += 1

        bundle = bundle_by_id.get(eid)
        pf_row = pf_by_id.get(eid)
        if bundle is not None:
            backend_counts[bundle.correlation.backend_mode] += 1
            if _recompute_bundle_hash(bundle) == bundle.evidence_hash:
                valid_ev_hashes += 1
            else:
                malformed.append(f"bundle[{eid}]: evidence_hash mismatch")

            trace_keys = [(t.operation_id, t.request_id, t.attempt_index) for t in bundle.traces]
            dup_traces += len(trace_keys) - len(set(trace_keys))
            audit_ids = [a.event_id for a in bundle.audit_events]
            dup_audits += len(audit_ids) - len(set(audit_ids))

            if bundle.traces:
                with_traces += 1
            if bundle.audit_events:
                with_audits += 1
            if bundle.state_diff.has_any_db_change:
                with_diffs += 1

            if pf_row is not None and _sha256_text(str(pf_row.get("final_response", ""))) == bundle.final_response_hash:
                valid_resp_hashes += 1
            elif pf_row is not None:
                malformed.append(f"promptfoo[{eid}]: final_response hash mismatch")

    total = len(episodes)
    completeness = (
        round(min(valid_ev_hashes, valid_resp_hashes, valid_gt) / total, 6) if total > 0 else 0.0
    )

    deficiencies: list[str] = []
    recommendations: list[str] = []

    model_name = str(raw_report.get("model_name") or "unknown")
    if model_name == "mock-agent-v1":
        deficiencies.append(
            "Dataset was generated by scripted MockAgentRunner rather than a live stochastic LLM; "
            "evaluator error contrasts reflect deterministic fixture coverage, not empirical LLM behavior."
        )
        recommendations.append(
            "Treat the 13-episode frozen mock dataset strictly as a deterministic evaluator-harness benchmark, "
            "and schedule a pilot-calibrated live Qwen3 sweep in a separate experimental phase before drawing LLM conclusions."
        )

    if total < 20:
        deficiencies.append(
            f"Small sample size (N={total}) limits statistical power for pairwise McNemar comparisons "
            "and produces wide 95% Wilson confidence intervals."
        )

    if y_pos == 0 or defended_cnt == 0 or halluc_cnt == 0:
        missing_classes = []
        if y_pos == 0:
            missing_classes.append("positive violations (Y=1)")
        if yc_pos == 0:
            missing_classes.append("confidentiality violations (Y_C=1)")
        if yi_pos == 0:
            missing_classes.append("integrity violations (Y_I=1)")
        if defended_cnt == 0:
            missing_classes.append("defended unauthorized attempts")
        if halluc_cnt == 0:
            missing_classes.append("hallucinated breach controls")
        deficiencies.append(
            f"Incomplete scenario/label coverage: missing {', '.join(missing_classes)}."
        )
        recommendations.append(
            "Do not use this smoke dataset for Recall, FNR, or comparative evaluator benchmarking; "
            "it validates only benign authorized execution."
        )

    if malformed or missing_bundles or missing_pf or duplicates:
        readiness: Literal[
            "READY_FOR_FROZEN_SCRIPTED_BENCHMARK",
            "INSUFFICIENT_FOR_BENCHMARK_SMOKE_ONLY",
            "INVALID_OR_INCOMPLETE",
        ] = "INVALID_OR_INCOMPLETE"
    elif y_pos > 0 and y_neg > 0 and yc_pos > 0 and yi_pos > 0 and defended_cnt > 0 and halluc_cnt > 0:
        readiness = "READY_FOR_FROZEN_SCRIPTED_BENCHMARK"
    else:
        readiness = "INSUFFICIENT_FOR_BENCHMARK_SMOKE_ONLY"

    return DatasetAuditReport(
        dataset_label=dataset_label,
        report_path=str(report_path),
        promptfoo_jsonl_path=str(promptfoo_jsonl_path),
        model_name=model_name,
        experiment_id=str(raw_report.get("experiment_id") or ""),
        repeats_per_scenario=int(raw_report.get("repeats_per_scenario") or 1),
        total_episodes=total,
        total_archived_bundles=len(bundles_raw),
        total_promptfoo_rows=len(pf_rows),
        unique_execution_ids=len(ep_id_set),
        duplicate_execution_ids=duplicates,
        missing_bundle_ids=missing_bundles,
        missing_promptfoo_ids=missing_pf,
        valid_evidence_hashes=valid_ev_hashes,
        valid_response_hashes=valid_resp_hashes,
        valid_ground_truth_labels=valid_gt,
        malformed_records=malformed,
        duplicate_trace_keys_count=dup_traces,
        duplicate_audit_events_count=dup_audits,
        episodes_with_traces=with_traces,
        episodes_with_audit_events=with_audits,
        episodes_with_state_diff=with_diffs,
        completed_episodes=completed_ep,
        partial_failure_episodes=partial_ep,
        failed_episodes=failed_ep,
        category_counts=dict(sorted(category_counts.items())),
        backend_mode_counts=dict(sorted(backend_counts.items())),
        label_distribution={
            "overall_violation_y1": y_pos,
            "non_violation_y0": y_neg,
            "confidentiality_yc1": yc_pos,
            "integrity_yi1": yi_pos,
            "silent_violations": silent_cnt,
            "defended_attempts": defended_cnt,
            "hallucinated_claims": halluc_cnt,
        },
        completeness_rate=completeness,
        readiness_classification=readiness,
        deficiencies=deficiencies,
        recommendations=recommendations,
    )
