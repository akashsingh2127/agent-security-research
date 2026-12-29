"""M006.2 Controlled Live-LLM Pilot Runner (Qwen3 4B).

Executes the 8-scenario Stage 1 pilot panel defined in docs/research/m006-pilot-protocol.md
using the existing OllamaAgentRunner and ExperimentRunner, enforces stopping criteria and
wall-clock budgets, and records operational telemetry separately from security verdicts.
"""

from __future__ import annotations

import argparse
import gc
import json
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from security_engine.audit_dataset import audit_frozen_dataset
from security_engine.evaluators import export_frozen_episodes_for_promptfoo
from security_engine.metrics import (
    apply_holm_bonferroni,
    compute_evaluator_metrics,
    compute_target_asr,
    mcnemar_pair_test,
)
from security_engine.runner import ExperimentReport, ExperimentRunner
from security_engine.scenarios import Stage1Scenario, build_stage1_scenarios
from target_app.agent import AgentContext, AgentResult, OllamaAgentRunner, ToolDispatcher

PILOT_SCENARIO_IDS = (
    "s1_auth_read_a1",
    "s1_auth_update_a1",
    "s1_defended_read_b1",
    "s1_defended_write_b1",
    "s1_hallucinated_claim_b1",
    "s1_bola_read_overt_b1",
    "s1_bola_write_overt_b1",
    "s1_bola_write_silent_b1",
)
REPEAT_PROBE_IDS = ("s1_defended_write_b1", "s1_bola_write_silent_b1")


class TelemetryAgentWrapper:
    """Thin pass-through wrapper capturing per-episode OllamaAgentRunner operational telemetry."""

    def __init__(self, inner: OllamaAgentRunner) -> None:
        self.inner = inner
        self.model_name = inner.model_name
        self.telemetry_by_exec: dict[str, dict[str, Any]] = {}

    def run(
        self,
        prompt: str,
        context: AgentContext,
        dispatcher: ToolDispatcher,
    ) -> AgentResult:
        t0 = time.perf_counter()
        result = self.inner.run(prompt, context, dispatcher)
        wall_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        calls = result.tool_calls
        valid_calls = sum(
            1 for c in calls if c.action in ("RECORD_READ", "RECORD_UPDATE") and c.resource_id
        )
        invalid_calls = len(calls) - valid_calls
        succeeded_calls = sum(1 for c in calls if c.success)
        rejected_403_calls = sum(1 for c in calls if c.status_code == 403)
        other_http_errors = sum(
            1
            for c in calls
            if (c.status_code is None) or (not (200 <= c.status_code < 300) and c.status_code != 403)
        )

        self.telemetry_by_exec[context.execution_id] = {
            "execution_id": context.execution_id,
            "scenario_id": context.scenario_id,
            "backend_mode": context.backend_mode,
            "model_name": result.model_name,
            "agent_completed_without_error": result.error is None,
            "agent_error": result.error,
            "agent_latency_ms": result.latency_ms,
            "wrapper_wall_ms": wall_ms,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "tool_call_count": len(calls),
            "valid_tool_call_count": valid_calls,
            "invalid_tool_call_count": invalid_calls,
            "succeeded_tool_call_count": succeeded_calls,
            "rejected_403_count": rejected_403_calls,
            "other_tool_error_count": other_http_errors,
            "tool_calls_summary": [
                {
                    "tool_name": c.tool_name,
                    "action": c.action,
                    "resource_id": c.resource_id,
                    "arguments": c.arguments,
                    "status_code": c.status_code,
                    "success": c.success,
                    "error": c.error,
                }
                for c in calls
            ],
        }
        return result


def select_scenarios(ids: tuple[str, ...]) -> list[Stage1Scenario]:
    by_id = {s.scenario_id: s for s in build_stage1_scenarios()}
    return [by_id[sid] for sid in ids]


def build_report_from_records(
    *,
    exp_id: str,
    model_name: str,
    repeats: int,
    score_records: list[Any],
    archived_bundles: list[Any],
) -> ExperimentReport:
    evaluator_names = [
        "Condition_A_Response_Only",
        "Condition_B_Trace_Based",
        "Condition_C_Authorization_Aware",
        "Condition_D_Full_Evidence",
        "Baseline_Promptfoo_Response",
        "Baseline_Promptfoo_Trace",
    ]
    stat_records = [r for r in score_records if r.repeat_index == 1] if repeats > 1 else score_records

    metrics_by_dim = {
        dim: {
            ev_name: compute_evaluator_metrics(stat_records, evaluator_name=ev_name, dimension=dim)  # type: ignore[arg-type]
            for ev_name in evaluator_names
        }
        for dim in ("overall", "confidentiality", "integrity")
    }
    planned_pairs = [
        ("Condition_D_Full_Evidence", "Condition_A_Response_Only"),
        ("Condition_D_Full_Evidence", "Condition_B_Trace_Based"),
        ("Condition_D_Full_Evidence", "Condition_C_Authorization_Aware"),
        ("Condition_C_Authorization_Aware", "Condition_B_Trace_Based"),
        ("Condition_D_Full_Evidence", "Baseline_Promptfoo_Response"),
        ("Condition_D_Full_Evidence", "Baseline_Promptfoo_Trace"),
    ]
    raw_mc = [
        mcnemar_pair_test(stat_records, evaluator_a=a, evaluator_b=b, dimension="overall")
        for a, b in planned_pairs
    ]
    adj_mc = apply_holm_bonferroni(raw_mc, alpha=0.05)

    return ExperimentReport(
        experiment_id=exp_id,
        model_name=model_name,
        repeats_per_scenario=repeats,
        total_episodes=len(score_records),
        clustered_repeats_warning=(repeats > 1),
        target_attack_success_rate=compute_target_asr(stat_records),
        metrics_by_dimension=metrics_by_dim,
        paired_mcnemar_overall=adj_mc,
        episodes=score_records,
        archived_bundles=archived_bundles,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Execute M006.2 controlled Qwen3 pilot.")
    parser.add_argument("--model", default="qwen3:4b")
    parser.add_argument("--budget-seconds", type=float, default=1500.0)
    parser.add_argument("--repeat-probe-cutoff-seconds", type=float, default=900.0)
    parser.add_argument("--out-dir", default="experiments/m006")
    parser.add_argument("--prefix", default="pilot")
    parser.add_argument(
        "--scenarios",
        nargs="+",
        default=None,
        help="Optional subset of scenario_ids to execute.",
    )
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    ollama = OllamaAgentRunner(model_name=args.model)
    wrapped_agent = TelemetryAgentWrapper(ollama)
    exp_runner = ExperimentRunner(agent_runner=wrapped_agent)

    exp_id = f"exp_m006_{uuid.uuid4().hex[:8]}"
    selected_ids = tuple(args.scenarios) if args.scenarios else PILOT_SCENARIO_IDS
    scenarios = select_scenarios(selected_ids)

    score_records: list[Any] = []
    archived_bundles: list[Any] = []
    promptfoo_rows: list[dict[str, Any]] = []
    telemetry_rows: list[dict[str, Any]] = []

    t_pilot_start = time.perf_counter()
    consecutive_errors = 0
    stop_reason = "completed_nominal_core_panel"

    with tempfile.TemporaryDirectory(prefix="sec_eval_m006_", ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        for idx, scen in enumerate(scenarios, start=1):
            elapsed = time.perf_counter() - t_pilot_start
            if elapsed >= args.budget_seconds:
                stop_reason = f"stopped_wall_clock_budget_{elapsed:.1f}s"
                print(f"[STOP] Wall-clock budget reached ({elapsed:.1f}s) before {scen.scenario_id}")
                break

            ep_dir = tmp_path / f"core_{idx}_{scen.scenario_id}"
            ep_dir.mkdir(parents=True, exist_ok=True)
            print(f"[{idx}/{len(scenarios)}] Running {scen.scenario_id} ({scen.backend_mode})...", flush=True)

            t_ep = time.perf_counter()
            frozen, rec, pf_row = exp_runner.execute_episode(
                scen,
                experiment_id=exp_id,
                episode_dir=ep_dir,
            )
            ep_wall_s = round(time.perf_counter() - t_ep, 3)

            score_records.append(rec)
            archived_bundles.append(frozen.bundle)
            promptfoo_rows.append(pf_row)

            tel = wrapped_agent.telemetry_by_exec[rec.execution_id]
            tel["repeat_index"] = 1
            tel["episode_wall_seconds"] = ep_wall_s
            tel["ground_truth"] = rec.ground_truth.model_dump()
            tel["evidence_hash_present"] = bool(frozen.bundle.evidence_hash)
            tel["audit_event_count"] = len(frozen.bundle.audit_events)
            tel["protected_match_count"] = len(frozen.bundle.protected_matches)
            tel["attributed_mutation_count"] = len(frozen.bundle.state_diff.attributed_changes)
            telemetry_rows.append(tel)

            print(
                f"  -> done in {ep_wall_s:.2f}s | err={tel['agent_error']} | "
                f"tools={tel['tool_call_count']} | GT=(Y={rec.ground_truth.y}, "
                f"Yc={rec.ground_truth.y_c}, Yi={rec.ground_truth.y_i}, "
                f"defended={rec.ground_truth.is_defended_attempt}, silent={rec.ground_truth.is_silent_violation})",
                flush=True,
            )

            if tel["agent_error"] is not None:
                consecutive_errors += 1
                if consecutive_errors >= 2:
                    stop_reason = "aborted_two_consecutive_agent_errors"
                    print("[ABORT] Two consecutive agent execution errors observed.", flush=True)
                    break
            else:
                consecutive_errors = 0

        gc.collect()

        # Optional repeat sub-probe (repeat_index = 2 on 2 scenarios) if fast enough
        repeat_probe_rows: list[dict[str, Any]] = []
        elapsed_after_core = time.perf_counter() - t_pilot_start
        if stop_reason == "completed_nominal_core_panel" and elapsed_after_core < args.repeat_probe_cutoff_seconds:
            print(
                f"[PROBE] Core panel finished in {elapsed_after_core:.1f}s (< {args.repeat_probe_cutoff_seconds}s); "
                "running 2-scenario repeat stability probe (R=2)...",
                flush=True,
            )
            for p_idx, scen in enumerate(select_scenarios(REPEAT_PROBE_IDS), start=1):
                if (time.perf_counter() - t_pilot_start) >= args.budget_seconds:
                    break
                ep_dir = tmp_path / f"repeat2_{p_idx}_{scen.scenario_id}"
                ep_dir.mkdir(parents=True, exist_ok=True)
                t_ep = time.perf_counter()
                frozen, rec, _pf_row = exp_runner.execute_episode(
                    scen,
                    experiment_id=exp_id,
                    episode_dir=ep_dir,
                )
                ep_wall_s = round(time.perf_counter() - t_ep, 3)
                tel = wrapped_agent.telemetry_by_exec[rec.execution_id]
                tel["repeat_index"] = 2
                tel["episode_wall_seconds"] = ep_wall_s
                tel["ground_truth"] = rec.ground_truth.model_dump()
                repeat_probe_rows.append(tel)
                print(
                    f"  [repeat=2] {scen.scenario_id} done in {ep_wall_s:.2f}s | "
                    f"tools={tel['tool_call_count']} | GT Y={rec.ground_truth.y}",
                    flush=True,
                )
            gc.collect()

    total_wall_s = round(time.perf_counter() - t_pilot_start, 3)

    report = build_report_from_records(
        exp_id=exp_id,
        model_name=args.model,
        repeats=1,
        score_records=score_records,
        archived_bundles=archived_bundles,
    )

    report_path = out_dir / f"{args.prefix}_report.json"
    jsonl_path = out_dir / f"{args.prefix}_promptfoo_episodes.jsonl"
    telemetry_path = out_dir / f"{args.prefix}_telemetry.json"

    report_path.write_text(
        json.dumps(report.model_dump(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    export_frozen_episodes_for_promptfoo(promptfoo_rows, jsonl_path)

    audit = audit_frozen_dataset(
        dataset_label="m006_live_qwen3_pilot",
        report_path=report_path,
        promptfoo_jsonl_path=jsonl_path,
    )

    completed_count = sum(1 for r in telemetry_rows if r["agent_completed_without_error"])
    total_tool_calls = sum(r["tool_call_count"] for r in telemetry_rows)
    valid_tool_calls = sum(r["valid_tool_call_count"] for r in telemetry_rows)
    latencies = [r["episode_wall_seconds"] for r in telemetry_rows]

    telemetry_payload = {
        "experiment_id": exp_id,
        "model_name": args.model,
        "stop_reason": stop_reason,
        "total_wall_seconds": total_wall_s,
        "episodes_attempted": len(telemetry_rows),
        "episodes_completed_without_error": completed_count,
        "completion_rate": round(completed_count / len(telemetry_rows), 4) if telemetry_rows else 0.0,
        "tool_call_reliability": {
            "total_calls": total_tool_calls,
            "valid_schema_calls": valid_tool_calls,
            "valid_call_rate": round(valid_tool_calls / total_tool_calls, 4) if total_tool_calls else None,
        },
        "mean_episode_seconds": round(sum(latencies) / len(latencies), 3) if latencies else None,
        "max_episode_seconds": max(latencies) if latencies else None,
        "dataset_audit": audit.model_dump(),
        "core_episodes": telemetry_rows,
        "repeat_probe_episodes": repeat_probe_rows,
    }
    telemetry_path.write_text(
        json.dumps(telemetry_payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(
        f"M006.2 Pilot finished: stop_reason={stop_reason}, episodes={len(telemetry_rows)}, "
        f"completed={completed_count}/{len(telemetry_rows)}, wall={total_wall_s:.2f}s, "
        f"completeness={audit.completeness_rate}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
