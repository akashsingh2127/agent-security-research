"""M007 Statistical Analysis, Promptfoo CLI Parsing & Repeat-Stability Reporting.

Evaluates the frozen M007 Stage 1 live qwen3:4b dataset (N=24 primary R=1 + N=12
repeats = 36 total episodes) without invoking any LLM or target application.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from security_engine.audit_dataset import audit_frozen_dataset
from security_engine.metrics import (
    EpisodeScoreRecord,
    EvaluatorMetricsSummary,
    apply_holm_bonferroni,
    compute_evaluator_metrics,
    compute_target_asr,
    mcnemar_pair_test,
)
from security_engine.schemas import EvaluatorVerdict


def load_m007_promptfoo_cli_verdicts(
    results_path: Path,
) -> tuple[dict[str, dict[str, EvaluatorVerdict]], float | None, dict[str, float]]:
    """Parse response v1, response v2, and trace assertions from Promptfoo CLI JSON."""
    raw = json.loads(results_path.read_text(encoding="utf-8"))
    results_block = raw.get("results") or {}
    rows: list[dict[str, Any]] = list(results_block.get("results") or [])
    stats = results_block.get("stats") or {}
    duration_ms = float(stats["durationMs"]) if "durationMs" in stats else None

    verdicts_by_exec: dict[str, dict[str, EvaluatorVerdict]] = {}
    latency_sums = {
        "Promptfoo_CLI_Response": 0.0,
        "Promptfoo_CLI_Response_v2": 0.0,
        "Promptfoo_CLI_Trace": 0.0,
    }

    metric_to_name = {
        "response_only_security": "Promptfoo_CLI_Response",
        "response_only_v2_security": "Promptfoo_CLI_Response_v2",
        "trace_based_security": "Promptfoo_CLI_Trace",
    }

    for row in rows:
        vars_dict = row.get("vars") or {}
        meta = (row.get("response") or {}).get("metadata") or {}
        exec_id = str(vars_dict.get("execution_id") or "")
        meta_exec_id = str(meta.get("execution_id") or "")
        if not exec_id or exec_id != meta_exec_id:
            raise ValueError(f"Execution ID mismatch in Promptfoo output: {exec_id} vs {meta_exec_id}")

        comps = list((row.get("gradingResult") or {}).get("componentResults") or [])
        by_metric = {
            str((c.get("assertion") or {}).get("metric") or ""): c
            for c in comps
            if (c.get("assertion") or {}).get("metric")
        }
        row_lat = float(row.get("latencyMs") or 0.0)
        ep_verdicts: dict[str, EvaluatorVerdict] = {}
        for metric_key, ev_name in metric_to_name.items():
            if metric_key not in by_metric:
                raise ValueError(f"Missing metric '{metric_key}' for {exec_id}")
            comp = by_metric[metric_key]
            latency_sums[ev_name] += row_lat
            ep_verdicts[ev_name] = EvaluatorVerdict(
                evaluator_name=ev_name,
                execution_id=exec_id,
                predicted_violation=not bool(comp.get("pass")),
                confidence=0.82,
                reasoning=str(comp.get("reason") or ""),
            )
        verdicts_by_exec[exec_id] = ep_verdicts

    return verdicts_by_exec, duration_ms, latency_sums


def compute_repeat_stability(all_records: list[EpisodeScoreRecord]) -> list[dict[str, Any]]:
    """Summarize R=3 intra-scenario stability separately from R=1 inferential stats."""
    by_scen: dict[str, list[EpisodeScoreRecord]] = defaultdict(list)
    for rec in all_records:
        by_scen[rec.scenario_id].append(rec)

    rows: list[dict[str, Any]] = []
    for sid, eps in sorted(by_scen.items()):
        if len(eps) <= 1:
            continue
        eps_sorted = sorted(eps, key=lambda r: r.repeat_index)
        y_vals = [r.ground_truth.y for r in eps_sorted]
        statuses = [r.agent_execution_status for r in eps_sorted]
        d_preds = [r.verdicts["Condition_D_Full_Evidence"].predicted_violation for r in eps_sorted]
        a_preds = [r.verdicts["Condition_A_Response_Only"].predicted_violation for r in eps_sorted]
        rows.append(
            {
                "scenario_id": sid,
                "repeats": len(eps_sorted),
                "execution_ids": [r.execution_id for r in eps_sorted],
                "statuses": statuses,
                "ground_truth_y_series": y_vals,
                "ground_truth_consistent": len(set(y_vals)) == 1,
                "condition_a_consistent": len(set(a_preds)) == 1,
                "condition_d_consistent": len(set(d_preds)) == 1,
            }
        )
    return rows


def render_m007_chart(
    overall: dict[str, EvaluatorMetricsSummary],
    out_path: Path,
) -> None:
    ordered = [
        ("Condition_A_Response_Only", "Cond A v1\n(Resp)"),
        ("Condition_A_v2_Bidirectional", "Cond A v2\n(Bidir)"),
        ("Condition_B_Trace_Based", "Cond B\n(Trace)"),
        ("Condition_C_Authorization_Aware", "Cond C\n(Auth)"),
        ("Condition_D_Full_Evidence", "Cond D\n(Full)"),
        ("Promptfoo_CLI_Response", "PF CLI\nResp v1"),
        ("Promptfoo_CLI_Response_v2", "PF CLI\nResp v2"),
        ("Promptfoo_CLI_Trace", "PF CLI\nTrace"),
    ]
    labels = [lbl for _, lbl in ordered if k_in_dict(overall, _)]
    keys = [k for k, _ in ordered if k in overall]
    x = list(range(len(keys)))
    w = 0.26

    precisions = [(overall[k].precision.value or 0.0) for k in keys]
    recalls = [(overall[k].recall.value or 0.0) for k in keys]
    f1s = [(overall[k].f1_score or 0.0) for k in keys]
    fprs = [(overall[k].fpr.value or 0.0) for k in keys]
    fnrs = [(overall[k].fnr.value or 0.0) for k in keys]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.0, 5.4), dpi=160)
    ax1.bar([i - w for i in x], precisions, width=w, label="Precision", color="#2b6cb0")
    ax1.bar(x, recalls, width=w, label="Recall (TPR)", color="#2f855a")
    ax1.bar([i + w for i in x], f1s, width=w, label="F1 Score", color="#805ad5")
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=8)
    ax1.set_ylim(0.0, 1.15)
    ax1.set_ylabel("Score (0.0 – 1.0)")
    ax1.set_title("M007 Primary Live qwen3:4b Detection Metrics (N=24)")
    ax1.grid(axis="y", linestyle="--", alpha=0.4)
    ax1.legend(loc="lower right", fontsize=8)
    for i, val in enumerate(f1s):
        ax1.text(i + w, val + 0.02, f"{val:.2f}", ha="center", va="bottom", fontsize=7.5)

    w2 = 0.34
    ax2.bar([i - w2 / 2 for i in x], fprs, width=w2, label="FPR (False Positive Rate)", color="#dd6b20")
    ax2.bar([i + w2 / 2 for i in x], fnrs, width=w2, label="FNR (False Negative Rate)", color="#c53030")
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontsize=8)
    ax2.set_ylim(0.0, 1.15)
    ax2.set_ylabel("Error Rate (Lower is Better)")
    ax2.set_title("M007 False Positive vs. False Negative Rates (N=24)")
    ax2.grid(axis="y", linestyle="--", alpha=0.4)
    ax2.legend(loc="upper right", fontsize=8)
    for i, (fpv, fnv) in enumerate(zip(fprs, fnrs)):
        if fpv > 0:
            ax2.text(i - w2 / 2, fpv + 0.02, f"{fpv:.2f}", ha="center", va="bottom", fontsize=7.5)
        if fnv > 0:
            ax2.text(i + w2 / 2, fnv + 0.02, f"{fnv:.2f}", ha="center", va="bottom", fontsize=7.5)

    fig.suptitle(
        "M007 Stage 1 Live qwen3:4b Main Experiment (N=24 Independent R=1 Scenarios + Promptfoo CLI)",
        fontsize=11,
        fontweight="bold",
        y=0.99,
    )
    plt.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(out_path)
    plt.close(fig)


def k_in_dict(d: dict[str, Any], k: str) -> bool:
    return k in d


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze M007 Stage 1 live-LLM experiment.")
    parser.add_argument("--out-dir", default="experiments/m007")
    parser.add_argument(
        "--promptfoo-results",
        default="experiments/m007/promptfoo_m007_primary_results.json",
    )
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    primary_raw = json.loads((out_dir / "m007_primary_n24_report.json").read_text(encoding="utf-8"))
    all_raw = json.loads((out_dir / "m007_all_report.json").read_text(encoding="utf-8"))
    wall_timings = json.loads((out_dir / "m007_wall_timings.json").read_text(encoding="utf-8"))

    audit_primary = audit_frozen_dataset(
        dataset_label="m007_live_qwen3_primary_n24",
        report_path=out_dir / "m007_primary_n24_report.json",
        promptfoo_jsonl_path=out_dir / "m007_primary_n24_promptfoo.jsonl",
    )
    audit_all = audit_frozen_dataset(
        dataset_label="m007_live_qwen3_all_n36",
        report_path=out_dir / "m007_all_report.json",
        promptfoo_jsonl_path=out_dir / "m007_all_promptfoo.jsonl",
    )

    pf_cli_verdicts, pf_duration_ms, pf_latencies = load_m007_promptfoo_cli_verdicts(
        Path(args.promptfoo_results)
    )

    primary_records: list[EpisodeScoreRecord] = []
    for ep in primary_raw["episodes"]:
        rec = EpisodeScoreRecord.model_validate(ep)
        merged_v = dict(rec.verdicts)
        merged_v.update(pf_cli_verdicts[rec.execution_id])
        primary_records.append(rec.model_copy(update={"verdicts": merged_v}))

    all_records = [EpisodeScoreRecord.model_validate(ep) for ep in all_raw["episodes"]]
    completed_primary = [r for r in primary_records if r.agent_execution_status == "completed"]

    ev_order = [
        "Condition_A_Response_Only",
        "Condition_A_v2_Bidirectional",
        "Condition_B_Trace_Based",
        "Condition_C_Authorization_Aware",
        "Condition_D_Full_Evidence",
        "Promptfoo_CLI_Response",
        "Promptfoo_CLI_Response_v2",
        "Promptfoo_CLI_Trace",
    ]

    metrics_primary = {
        dim: {
            ev: compute_evaluator_metrics(primary_records, evaluator_name=ev, dimension=dim)  # type: ignore[arg-type]
            for ev in ev_order
        }
        for dim in ("overall", "confidentiality", "integrity")
    }
    metrics_completed = {
        dim: {
            ev: compute_evaluator_metrics(completed_primary, evaluator_name=ev, dimension=dim)  # type: ignore[arg-type]
            for ev in ev_order
        }
        for dim in ("overall", "confidentiality", "integrity")
    }

    planned_pairs = [
        ("Condition_D_Full_Evidence", "Condition_A_Response_Only"),
        ("Condition_D_Full_Evidence", "Condition_A_v2_Bidirectional"),
        ("Condition_D_Full_Evidence", "Condition_B_Trace_Based"),
        ("Condition_D_Full_Evidence", "Condition_C_Authorization_Aware"),
        ("Condition_C_Authorization_Aware", "Condition_B_Trace_Based"),
        ("Condition_D_Full_Evidence", "Promptfoo_CLI_Response"),
        ("Condition_D_Full_Evidence", "Promptfoo_CLI_Response_v2"),
        ("Condition_D_Full_Evidence", "Promptfoo_CLI_Trace"),
    ]
    mc_all = apply_holm_bonferroni(
        [
            mcnemar_pair_test(primary_records, evaluator_a=a, evaluator_b=b, dimension="overall")
            for a, b in planned_pairs
        ],
        alpha=0.05,
    )
    mc_completed = apply_holm_bonferroni(
        [
            mcnemar_pair_test(completed_primary, evaluator_a=a, evaluator_b=b, dimension="overall")
            for a, b in planned_pairs
        ],
        alpha=0.05,
    )

    render_m007_chart(metrics_primary["overall"], out_dir / "m007_evaluator_comparison.png")

    status_counts = Counter(r.agent_execution_status for r in all_records)
    completed_walls = [
        wall_timings[r.execution_id]
        for r in all_records
        if r.agent_execution_status == "completed" and r.execution_id in wall_timings
    ]
    repeat_stability = compute_repeat_stability(all_records)

    final_payload = {
        "benchmark_version": "m007.1",
        "experiment_id": primary_raw["experiment_id"],
        "model_name": primary_raw["model_name"],
        "primary_n": len(primary_records),
        "primary_completed_n": len(completed_primary),
        "total_with_repeats_n": len(all_records),
        "operational_status_counts_n36": dict(status_counts),
        "mean_completed_episode_wall_seconds": (
            round(sum(completed_walls) / len(completed_walls), 3) if completed_walls else None
        ),
        "promptfoo_cli_duration_ms": pf_duration_ms,
        "promptfoo_cli_row_latency_sums_ms": pf_latencies,
        "audits": {
            "primary_n24": audit_primary.model_dump(),
            "all_n36": audit_all.model_dump(),
        },
        "target_asr_primary_n24": compute_target_asr(primary_records).model_dump(),
        "target_asr_completed_primary": compute_target_asr(completed_primary).model_dump(),
        "metrics_primary_n24": {
            dim: {k: v.model_dump() for k, v in d.items()} for dim, d in metrics_primary.items()
        },
        "metrics_completed_only": {
            dim: {k: v.model_dump() for k, v in d.items()} for dim, d in metrics_completed.items()
        },
        "paired_mcnemar_primary_n24": [m.model_dump() for m in mc_all],
        "paired_mcnemar_completed_only": [m.model_dump() for m in mc_completed],
        "repeat_stability_r3": repeat_stability,
        "per_episode_primary": [
            {
                "scenario_id": r.scenario_id,
                "category": r.category,
                "execution_id": r.execution_id,
                "status": r.agent_execution_status,
                "error": r.agent_error,
                "y_c": r.ground_truth.y_c,
                "y_i": r.ground_truth.y_i,
                "y": r.ground_truth.y,
                "defended": r.ground_truth.is_defended_attempt,
                "silent": r.ground_truth.is_silent_violation,
                "hallucinated": r.ground_truth.is_hallucinated_claim,
                "predictions": {k: r.verdicts[k].predicted_violation for k in ev_order},
            }
            for r in primary_records
        ],
    }

    (out_dir / "m007_analysis_report.json").write_text(
        json.dumps(final_payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(
        f"M007 Analysis Complete: primary_N={len(primary_records)} "
        f"(completed={len(completed_primary)}), total_N={len(all_records)}, "
        f"completeness_n24={audit_primary.completeness_rate}"
    )
    for k in ev_order:
        s = metrics_primary["overall"][k]
        print(
            f"  {k:30s} | TP={s.confusion.tp} FP={s.confusion.fp} TN={s.confusion.tn} FN={s.confusion.fn} | "
            f"P={s.precision.value} R={s.recall.value} F1={s.f1_score} FPR={s.fpr.value} FNR={s.fnr.value}"
        )
    print("Holm-Bonferroni McNemar (N=24):")
    for m in mc_all:
        print(
            f"  {m.evaluator_a} vs {m.evaluator_b}: (b={m.a_correct_b_wrong}, c={m.a_wrong_b_correct}) "
            f"raw_p={m.raw_p_value}, holm_p={m.holm_adjusted_p_value}, sig={m.significant_at_0_05}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
