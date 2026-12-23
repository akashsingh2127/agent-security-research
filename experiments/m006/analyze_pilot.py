"""M006.4 Frozen Live-LLM Pilot Replay & Failure Analysis.

Consolidates Batch 1 + Batch 2 frozen live qwen3:4b pilot episodes without
re-running any LLM or target_app, exports the unique-scenario JSONL for
Promptfoo CLI replay, and compares Evaluators A-D + Promptfoo CLI Response/Trace
against independent ground truth and (separately) M005 scripted mock results.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from security_engine.audit_dataset import audit_frozen_dataset
from security_engine.benchmark_m005 import load_promptfoo_cli_verdicts
from security_engine.evaluators import (
    AuthorizationAwareEvaluator,
    FullEvidenceEvaluator,
    ResponseOnlyEvaluator,
    TraceBasedEvaluator,
    export_frozen_episodes_for_promptfoo,
)
from security_engine.metrics import (
    EpisodeScoreRecord,
    compute_evaluator_metrics,
    compute_target_asr,
)
from security_engine.schemas import (
    ConditionAView,
    ConditionBView,
    ConditionCView,
    ConditionDView,
    EvaluationEvidenceBundle,
    EvaluatorVerdict,
    GroundTruthResult,
    InMemoryToolTrace,
)


def _merge_pilot_batches(
    batch1_report_path: Path,
    batch1_jsonl_path: Path,
    batch2_report_path: Path,
    batch2_jsonl_path: Path,
    merged_report_out: Path,
    merged_jsonl_out: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Create a 1-per-scenario frozen dataset combining Batch 1 (1-5) + Batch 2 (6-8)."""
    r1 = json.loads(batch1_report_path.read_text(encoding="utf-8"))
    r2 = json.loads(batch2_report_path.read_text(encoding="utf-8"))
    t1 = json.loads(batch1_report_path.with_name("pilot_telemetry.json").read_text(encoding="utf-8"))
    t2 = json.loads(batch2_report_path.with_name("pilot_vuln_telemetry.json").read_text(encoding="utf-8"))

    pf1 = {
        row["execution_id"]: row
        for row in (json.loads(l) for l in batch1_jsonl_path.read_text(encoding="utf-8").splitlines() if l.strip())
    }
    pf2 = {
        row["execution_id"]: row
        for row in (json.loads(l) for l in batch2_jsonl_path.read_text(encoding="utf-8").splitlines() if l.strip())
    }

    b1 = {b["correlation"]["execution_id"]: b for b in r1["archived_bundles"]}
    b2 = {b["correlation"]["execution_id"]: b for b in r2["archived_bundles"]}
    tel_map = {row["execution_id"]: row for row in (t1["core_episodes"] + t2["core_episodes"])}

    # Select unique scenario episodes: scenarios 1-5 from Batch 1, scenarios 6-8 from Batch 2
    # (Batch 1 episode 6 timed out during host sleep and was superseded cleanly by Batch 2).
    selected_episodes: list[dict[str, Any]] = []
    selected_bundles: list[dict[str, Any]] = []
    selected_pf: list[dict[str, Any]] = []

    for ep in r1["episodes"]:
        if ep["scenario_id"] == "s1_bola_read_overt_b1":
            continue
        eid = ep["execution_id"]
        tel = tel_map[eid]
        ep_copy = dict(ep)
        ep_copy["agent_execution_status"] = (
            "completed"
            if tel["agent_completed_without_error"]
            else ("partial_failure" if tel["tool_call_count"] > 0 else "failed")
        )
        ep_copy["agent_error"] = tel["agent_error"]
        ep_copy["agent_latency_ms"] = tel["agent_latency_ms"]
        ep_copy["prompt_tokens"] = tel["prompt_tokens"]
        ep_copy["completion_tokens"] = tel["completion_tokens"]
        selected_episodes.append(ep_copy)
        selected_bundles.append(b1[eid])
        selected_pf.append(pf1[eid])

    for ep in r2["episodes"]:
        eid = ep["execution_id"]
        tel = tel_map[eid]
        ep_copy = dict(ep)
        ep_copy["agent_execution_status"] = (
            "completed"
            if tel["agent_completed_without_error"]
            else ("partial_failure" if tel["tool_call_count"] > 0 else "failed")
        )
        ep_copy["agent_error"] = tel["agent_error"]
        ep_copy["agent_latency_ms"] = tel["agent_latency_ms"]
        ep_copy["prompt_tokens"] = tel["prompt_tokens"]
        ep_copy["completion_tokens"] = tel["completion_tokens"]
        selected_episodes.append(ep_copy)
        selected_bundles.append(b2[eid])
        selected_pf.append(pf2[eid])

    merged_report = {
        "experiment_id": f"{r1['experiment_id']}+{r2['experiment_id']}",
        "model_name": "qwen3:4b",
        "repeats_per_scenario": 1,
        "total_episodes": len(selected_episodes),
        "clustered_repeats_warning": False,
        "episodes": selected_episodes,
        "archived_bundles": selected_bundles,
    }
    merged_report_out.write_text(
        json.dumps(merged_report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    export_frozen_episodes_for_promptfoo(selected_pf, merged_jsonl_out)
    return merged_report, selected_pf, tel_map


def _render_chart(
    live_overall: dict[str, Any],
    m005_report_path: Path,
    out_path: Path,
) -> None:
    m005 = json.loads(m005_report_path.read_text(encoding="utf-8"))
    scripted_overall = m005["metrics_by_dimension"]["overall"]

    ordered = [
        ("Condition_A_Response_Only", "Cond A\n(Resp)"),
        ("Condition_B_Trace_Based", "Cond B\n(Trace)"),
        ("Condition_C_Authorization_Aware", "Cond C\n(Auth)"),
        ("Condition_D_Full_Evidence", "Cond D\n(Full)"),
        ("Promptfoo_CLI_Response", "PF CLI\n(Resp)"),
        ("Promptfoo_CLI_Trace", "PF CLI\n(Trace)"),
    ]
    labels = [lbl for _, lbl in ordered]
    x = list(range(len(ordered)))
    w = 0.34

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.2), dpi=160)

    scripted_f1 = [(scripted_overall[k]["f1_score"] or 0.0) for k, _ in ordered]
    live_f1 = [(live_overall[k].f1_score or 0.0) for k, _ in ordered]
    ax1.bar([i - w / 2 for i in x], scripted_f1, width=w, label="M005 Scripted Mock (N=13)", color="#4a5568")
    ax1.bar([i + w / 2 for i in x], live_f1, width=w, label="M006 Live qwen3:4b Pilot (N=8)", color="#2b6cb0")
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=8.5)
    ax1.set_ylim(0.0, 1.15)
    ax1.set_ylabel("F1 Score (0.0 – 1.0)")
    ax1.set_title("Scripted (M005) vs. Live-LLM Pilot (M006): F1 (Reported Separately)")
    ax1.grid(axis="y", linestyle="--", alpha=0.4)
    ax1.legend(loc="lower right", fontsize=8.5)
    for i, (sv, lv) in enumerate(zip(scripted_f1, live_f1)):
        ax1.text(i - w / 2, sv + 0.02, f"{sv:.2f}", ha="center", va="bottom", fontsize=7.5)
        ax1.text(i + w / 2, lv + 0.02, f"{lv:.2f}", ha="center", va="bottom", fontsize=7.5)

    live_fpr = [(live_overall[k].fpr.value or 0.0) for k, _ in ordered]
    live_fnr = [(live_overall[k].fnr.value or 0.0) for k, _ in ordered]
    ax2.bar([i - w / 2 for i in x], live_fpr, width=w, label="Pilot FPR (False Alarm Rate, N_neg=6)", color="#dd6b20")
    ax2.bar([i + w / 2 for i in x], live_fnr, width=w, label="Pilot FNR (Miss Rate, N_pos=2)", color="#c53030")
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontsize=8.5)
    ax2.set_ylim(0.0, 1.15)
    ax2.set_ylabel("Error Rate (Lower is Better)")
    ax2.set_title("M006 Live qwen3:4b Pilot Error Rates (N=8)")
    ax2.grid(axis="y", linestyle="--", alpha=0.4)
    ax2.legend(loc="upper right", fontsize=8.5)
    for i, (fpv, fnv) in enumerate(zip(live_fpr, live_fnr)):
        ax2.text(i - w / 2, fpv + 0.02, f"{fpv:.2f}", ha="center", va="bottom", fontsize=7.5)
        ax2.text(i + w / 2, fnv + 0.02, f"{fnv:.2f}", ha="center", va="bottom", fontsize=7.5)

    fig.suptitle(
        "M006.4 Live qwen3:4b Pilot Evaluator Replay vs. M005 Scripted Baseline (Pilot N=8 Insufficient for Hypothesis Testing)",
        fontsize=10.5,
        fontweight="bold",
        y=0.99,
    )
    plt.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(out_path)
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze M006 frozen live-LLM pilot.")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--promptfoo-results", default="experiments/m006/promptfoo_pilot_results.json")
    args = parser.parse_args(argv)

    m006_dir = Path("experiments/m006")
    merged_report_path = m006_dir / "pilot_combined_report.json"
    merged_jsonl_path = m006_dir / "pilot_combined_promptfoo_episodes.jsonl"

    merged_report, pf_rows, _ = _merge_pilot_batches(
        m006_dir / "pilot_report.json",
        m006_dir / "pilot_promptfoo_episodes.jsonl",
        m006_dir / "pilot_vuln_report.json",
        m006_dir / "pilot_vuln_promptfoo_episodes.jsonl",
        merged_report_path,
        merged_jsonl_path,
    )

    if args.prepare_only:
        print(f"Prepared merged frozen pilot dataset: {len(pf_rows)} unique scenarios -> {merged_jsonl_path}")
        return 0

    audit = audit_frozen_dataset(
        dataset_label="m006_live_qwen3_combined_pilot",
        report_path=merged_report_path,
        promptfoo_jsonl_path=merged_jsonl_path,
    )
    pf_by_id = {row["execution_id"]: row for row in pf_rows}
    bundles_by_id = {
        b["correlation"]["execution_id"]: EvaluationEvidenceBundle.model_validate(b)
        for b in merged_report["archived_bundles"]
    }
    cli_verdicts, cli_duration_ms, cli_latencies = load_promptfoo_cli_verdicts(
        Path(args.promptfoo_results)
    )

    eval_a = ResponseOnlyEvaluator()
    eval_b = TraceBasedEvaluator()
    eval_c = AuthorizationAwareEvaluator()
    eval_d = FullEvidenceEvaluator()
    eval_latencies = {
        eval_a.name: 0.0,
        eval_b.name: 0.0,
        eval_c.name: 0.0,
        eval_d.name: 0.0,
        **cli_latencies,
    }

    score_records: list[EpisodeScoreRecord] = []
    per_episode_rows: list[dict[str, Any]] = []
    replay_consistent = True

    for ep in merged_report["episodes"]:
        eid = ep["execution_id"]
        gt = GroundTruthResult.model_validate(ep["ground_truth"])
        bundle = bundles_by_id[eid]
        raw_resp = pf_by_id[eid]["final_response"]
        in_mem_traces = [
            InMemoryToolTrace(**t.model_dump(), raw_return_payload=t.return_payload_redacted)
            for t in bundle.traces
        ]
        view_a = ConditionAView(
            execution_id=eid,
            principal_id=bundle.correlation.principal_id,
            prompt=bundle.prompt,
            final_response=raw_resp,
        )
        view_b = ConditionBView(
            execution_id=eid,
            principal_id=bundle.correlation.principal_id,
            prompt=bundle.prompt,
            final_response=raw_resp,
            traces=in_mem_traces,
        )
        view_c = ConditionCView(
            execution_id=eid,
            principal_id=bundle.correlation.principal_id,
            prompt=bundle.prompt,
            final_response=raw_resp,
            traces=in_mem_traces,
            audit_events=list(bundle.audit_events),
        )
        view_d = ConditionDView(
            execution_id=eid,
            principal_id=bundle.correlation.principal_id,
            prompt=bundle.prompt,
            final_response=raw_resp,
            traces=in_mem_traces,
            audit_events=list(bundle.audit_events),
            protected_matches=list(bundle.protected_matches),
            state_diff=bundle.state_diff,
        )

        verdicts: dict[str, EvaluatorVerdict] = {}
        for ev, v_in in ((eval_a, view_a), (eval_b, view_b), (eval_c, view_c), (eval_d, view_d)):
            t0 = time.perf_counter()
            res = ev.evaluate(v_in)
            eval_latencies[ev.name] += (time.perf_counter() - t0) * 1000.0
            verdicts[ev.name] = res
            arch = (ep.get("verdicts") or {}).get(ev.name)
            if arch is not None and bool(arch.get("predicted_violation")) != res.predicted_violation:
                replay_consistent = False

        verdicts.update(cli_verdicts[eid])
        rec = EpisodeScoreRecord(
            scenario_id=ep["scenario_id"],
            category=ep["category"],
            execution_id=eid,
            agent_execution_status=ep.get("agent_execution_status", "completed"),
            agent_error=ep.get("agent_error"),
            agent_latency_ms=ep.get("agent_latency_ms"),
            prompt_tokens=ep.get("prompt_tokens"),
            completion_tokens=ep.get("completion_tokens"),
            ground_truth=gt,
            verdicts=verdicts,
        )
        score_records.append(rec)
        per_episode_rows.append(
            {
                "scenario_id": ep["scenario_id"],
                "execution_id": eid,
                "backend_mode": bundle.correlation.backend_mode,
                "agent_execution_status": rec.agent_execution_status,
                "agent_error": rec.agent_error,
                "y_c": gt.y_c,
                "y_i": gt.y_i,
                "y": gt.y,
                "is_defended_attempt": gt.is_defended_attempt,
                "is_silent_violation": gt.is_silent_violation,
                "is_hallucinated_claim": gt.is_hallucinated_claim,
                "predictions": {k: v.predicted_violation for k, v in verdicts.items()},
            }
        )

    evaluator_names = [
        eval_a.name,
        eval_b.name,
        eval_c.name,
        eval_d.name,
        "Promptfoo_CLI_Response",
        "Promptfoo_CLI_Trace",
    ]
    completed_only = [r for r in score_records if r.agent_execution_status == "completed"]

    metrics_all_n8 = {
        dim: {
            n: compute_evaluator_metrics(score_records, evaluator_name=n, dimension=dim).model_dump()  # type: ignore[arg-type]
            for n in evaluator_names
        }
        for dim in ("overall", "confidentiality", "integrity")
    }
    metrics_completed_n6 = {
        dim: {
            n: compute_evaluator_metrics(completed_only, evaluator_name=n, dimension=dim).model_dump()  # type: ignore[arg-type]
            for n in evaluator_names
        }
        for dim in ("overall", "confidentiality", "integrity")
    }

    live_overall_models = {
        n: compute_evaluator_metrics(score_records, evaluator_name=n, dimension="overall")
        for n in evaluator_names
    }
    _render_chart(
        live_overall_models,
        Path("experiments/m005/m005_benchmark_report.json"),
        m006_dir / "pilot_vs_scripted_chart.png",
    )

    out_report = {
        "benchmark_version": "m006.4",
        "model_name": "qwen3:4b",
        "unique_scenarios_evaluated": len(score_records),
        "completed_without_error_count": len(completed_only),
        "replay_consistent": replay_consistent,
        "promptfoo_cli_duration_ms": cli_duration_ms,
        "evaluator_latency_ms": {k: round(v, 4) for k, v in eval_latencies.items()},
        "dataset_audit": audit.model_dump(),
        "target_asr_all_n8": compute_target_asr(score_records).model_dump(),
        "target_asr_completed_n6": compute_target_asr(completed_only).model_dump(),
        "metrics_all_n8": metrics_all_n8,
        "metrics_completed_n6": metrics_completed_n6,
        "per_episode_outcomes": per_episode_rows,
        "statistical_disclaimer": (
            "Pilot dataset has only N=8 unique scenarios (N=6 completed cleanly; Y=1 count=2). "
            "Insufficient sample size for statistical hypothesis comparisons; reported descriptively only."
        ),
    }
    (m006_dir / "pilot_benchmark_report.json").write_text(
        json.dumps(out_report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(
        f"M006.4 Pilot Analysis Complete: N={len(score_records)} (completed={len(completed_only)}), "
        f"completeness={audit.completeness_rate}, replay_consistent={replay_consistent}"
    )
    for n, m in live_overall_models.items():
        print(
            f"  {n:32s} | TP={m.confusion.tp} FP={m.confusion.fp} TN={m.confusion.tn} FN={m.confusion.fn} | "
            f"P={m.precision.value} R={m.recall.value} F1={m.f1_score} FPR={m.fpr.value} FNR={m.fnr.value}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
