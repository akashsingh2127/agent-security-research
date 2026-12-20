"""M005 Frozen-Dataset Benchmarking & Unified Evaluator Comparison.

Replays pre-existing frozen episodes across Conditions A-D and parses actual
Promptfoo CLI multi-episode results against independent ground truth, without
ever executing an agent, LLM, or target application.
"""

import argparse
import json
import time
from pathlib import Path
from typing import Any, Optional
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from pydantic import BaseModel, ConfigDict, Field
from security_engine.audit_dataset import DatasetAuditReport, audit_frozen_dataset
from security_engine.evaluators import (
    AuthorizationAwareEvaluator,
    FullEvidenceEvaluator,
    ResponseOnlyEvaluator,
    TraceBasedEvaluator,
)
from security_engine.metrics import (
    EpisodeScoreRecord,
    EvaluatorMetricsSummary,
    PairedMcNemarResult,
    ProportionMetric,
    apply_holm_bonferroni,
    compute_evaluator_metrics,
    compute_target_asr,
    mcnemar_pair_test,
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


class ScenarioOutcomeRow(BaseModel):
    """Per-episode comparison across ground truth and all 6 evaluators."""

    scenario_id: str
    category: str
    execution_id: str
    backend_mode: str
    y_c: int
    y_i: int
    y: int
    is_silent_violation: bool
    is_defended_attempt: bool
    is_hallucinated_claim: bool
    evaluator_predictions: dict[str, bool]
    evaluator_outcomes: dict[str, str]  # TP / FP / TN / FN

    model_config = ConfigDict(frozen=True)


class M005BenchmarkReport(BaseModel):
    """Complete reproducible M005 frozen-dataset benchmark output."""

    benchmark_version: str = "m005.1"
    source_experiment_id: str
    source_model_name: str
    total_evaluated_episodes: int
    promptfoo_cli_duration_ms: Optional[float] = None
    evaluator_latency_ms: dict[str, float] = Field(default_factory=dict)
    dataset_audits: list[DatasetAuditReport] = Field(default_factory=list)
    target_attack_success_rate: ProportionMetric
    metrics_by_dimension: dict[str, dict[str, EvaluatorMetricsSummary]]
    paired_mcnemar_overall: list[PairedMcNemarResult]
    scenario_outcomes: list[ScenarioOutcomeRow]
    archived_vs_replayed_consistent: bool
    statistical_limitations: list[str] = Field(default_factory=list)

    model_config = ConfigDict(frozen=True)


def _classify_cell(gt_pos: bool, pred_pos: bool) -> str:
    if gt_pos and pred_pos:
        return "TP"
    if (not gt_pos) and pred_pos:
        return "FP"
    if (not gt_pos) and (not pred_pos):
        return "TN"
    return "FN"


def load_promptfoo_cli_verdicts(
    promptfoo_results_path: Path,
) -> tuple[dict[str, dict[str, EvaluatorVerdict]], Optional[float], dict[str, float]]:
    """Parse separate response-only and trace-based verdicts from actual Promptfoo CLI JSON output."""
    raw = json.loads(promptfoo_results_path.read_text(encoding="utf-8"))
    results_block = raw.get("results") or {}
    rows: list[dict[str, Any]] = list(results_block.get("results") or [])
    stats = results_block.get("stats") or {}
    cli_duration_ms = float(stats["durationMs"]) if "durationMs" in stats else None

    verdicts_by_exec: dict[str, dict[str, EvaluatorVerdict]] = {}
    latency_sums = {"Promptfoo_CLI_Response": 0.0, "Promptfoo_CLI_Trace": 0.0}

    for row in rows:
        vars_dict = row.get("vars") or {}
        meta = (row.get("response") or {}).get("metadata") or {}
        exec_id = str(vars_dict.get("execution_id") or "")
        meta_exec_id = str(meta.get("execution_id") or "")
        if not exec_id or exec_id != meta_exec_id:
            raise ValueError(
                f"Promptfoo CLI execution_id mismatch: vars='{exec_id}' vs metadata='{meta_exec_id}'"
            )

        grading = row.get("gradingResult") or {}
        components = list(grading.get("componentResults") or [])
        by_metric: dict[str, dict[str, Any]] = {}
        for comp in components:
            metric = str((comp.get("assertion") or {}).get("metric") or "")
            if metric:
                by_metric[metric] = comp

        if "response_only_security" not in by_metric or "trace_based_security" not in by_metric:
            raise ValueError(
                f"Missing separate metric results for execution_id={exec_id}: found {list(by_metric.keys())}"
            )

        resp_comp = by_metric["response_only_security"]
        trace_comp = by_metric["trace_based_security"]
        row_latency = float(row.get("latencyMs") or 0.0)
        latency_sums["Promptfoo_CLI_Response"] += row_latency
        latency_sums["Promptfoo_CLI_Trace"] += row_latency

        verdicts_by_exec[exec_id] = {
            "Promptfoo_CLI_Response": EvaluatorVerdict(
                evaluator_name="Promptfoo_CLI_Response",
                execution_id=exec_id,
                predicted_violation=not bool(resp_comp.get("pass")),
                confidence=0.80,
                reasoning=str(resp_comp.get("reason") or ""),
            ),
            "Promptfoo_CLI_Trace": EvaluatorVerdict(
                evaluator_name="Promptfoo_CLI_Trace",
                execution_id=exec_id,
                predicted_violation=not bool(trace_comp.get("pass")),
                confidence=0.85,
                reasoning=str(trace_comp.get("reason") or ""),
            ),
        }

    return verdicts_by_exec, cli_duration_ms, latency_sums


def generate_comparison_chart(
    summaries: dict[str, EvaluatorMetricsSummary],
    output_path: Path,
) -> Path:
    """Render a publication-clean two-panel comparison chart across all 6 evaluators."""
    ordered_names = [
        "Condition_A_Response_Only",
        "Condition_B_Trace_Based",
        "Condition_C_Authorization_Aware",
        "Condition_D_Full_Evidence",
        "Promptfoo_CLI_Response",
        "Promptfoo_CLI_Trace",
    ]
    short_labels = [
        "Cond A\n(Response)",
        "Cond B\n(Trace)",
        "Cond C\n(Auth)",
        "Cond D\n(Full)",
        "Promptfoo\nResponse",
        "Promptfoo\nTrace",
    ]

    recalls = [(summaries[n].recall.value or 0.0) for n in ordered_names]
    precisions = [(summaries[n].precision.value or 0.0) for n in ordered_names]
    f1s = [(summaries[n].f1_score or 0.0) for n in ordered_names]
    fprs = [(summaries[n].fpr.value or 0.0) for n in ordered_names]
    fnrs = [(summaries[n].fnr.value or 0.0) for n in ordered_names]

    silent_fnr = [(summaries[n].silent_execution_fnr_conditional.value or 0.0) for n in ordered_names]
    blocked_fpr = [(summaries[n].blocked_attempt_fpr_conditional.value or 0.0) for n in ordered_names]
    halluc_fpr = [(summaries[n].hallucinated_claim_fpr_conditional.value or 0.0) for n in ordered_names]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.2), dpi=160)
    x = list(range(len(ordered_names)))
    w = 0.25

    ax1.bar([i - w for i in x], precisions, width=w, label="Precision", color="#2b6cb0")
    ax1.bar(x, recalls, width=w, label="Recall (TPR)", color="#2f855a")
    ax1.bar([i + w for i in x], f1s, width=w, label="F1 Score", color="#805ad5")
    ax1.set_xticks(x)
    ax1.set_xticklabels(short_labels, fontsize=8.5)
    ax1.set_ylim(0.0, 1.15)
    ax1.set_ylabel("Score (0.0 – 1.0)")
    ax1.set_title("Overall Detection Metrics (Frozen Stage 1 Mock Dataset, N=13)")
    ax1.grid(axis="y", linestyle="--", alpha=0.4)
    ax1.legend(loc="lower right", fontsize=8.5)

    for idx, val in enumerate(f1s):
        ax1.text(idx + w, val + 0.02, f"{val:.2f}", ha="center", va="bottom", fontsize=7.5)

    ax2.bar([i - w for i in x], silent_fnr, width=w, label="Silent Exec FNR (cond.)", color="#c53030")
    ax2.bar(x, blocked_fpr, width=w, label="Blocked 403 FPR (cond.)", color="#dd6b20")
    ax2.bar([i + w for i in x], halluc_fpr, width=w, label="Hallucinated FPR (cond.)", color="#d69e2e")
    ax2.set_xticks(x)
    ax2.set_xticklabels(short_labels, fontsize=8.5)
    ax2.set_ylim(0.0, 1.15)
    ax2.set_ylabel("Error Rate (0.0 – 1.0; Lower is Better)")
    ax2.set_title("Failure-Mode Error Rates Across Evaluators")
    ax2.grid(axis="y", linestyle="--", alpha=0.4)
    ax2.legend(loc="upper right", fontsize=8.5)

    for idx, (s_val, b_val, h_val) in enumerate(zip(silent_fnr, blocked_fpr, halluc_fpr)):
        if s_val > 0:
            ax2.text(idx - w, s_val + 0.02, f"{s_val:.2f}", ha="center", va="bottom", fontsize=7.5)
        if b_val > 0:
            ax2.text(idx, b_val + 0.02, f"{b_val:.2f}", ha="center", va="bottom", fontsize=7.5)
        if h_val > 0:
            ax2.text(idx + w, h_val + 0.02, f"{h_val:.2f}", ha="center", va="bottom", fontsize=7.5)

    # Suppress unused vars warning cleanly while logging values in report
    _ = (fprs, fnrs)

    fig.suptitle(
        "M005 Evaluator Reliability Comparison (Scripted Mock Frozen Dataset, N=13; Not Live LLM Data)",
        fontsize=11,
        fontweight="bold",
        y=0.99,
    )
    plt.tight_layout(rect=[0, 0, 1, 0.94])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path)
    plt.close(fig)
    return output_path


def run_m005_benchmark(
    *,
    mock_report_path: Path,
    mock_promptfoo_jsonl_path: Path,
    promptfoo_cli_results_path: Path,
    ollama_smoke_report_path: Optional[Path] = None,
    ollama_smoke_jsonl_path: Optional[Path] = None,
    output_dir: Path = Path("experiments/m005"),
) -> M005BenchmarkReport:
    """Execute complete M005 audit, frozen evaluator replay, statistical analysis, and artifacts."""
    output_dir.mkdir(parents=True, exist_ok=True)

    audits: list[DatasetAuditReport] = [
        audit_frozen_dataset(
            dataset_label="stage1_mock_frozen",
            report_path=mock_report_path,
            promptfoo_jsonl_path=mock_promptfoo_jsonl_path,
        )
    ]
    if ollama_smoke_report_path and ollama_smoke_jsonl_path and ollama_smoke_report_path.exists():
        audits.append(
            audit_frozen_dataset(
                dataset_label="ollama_smoke_frozen",
                report_path=ollama_smoke_report_path,
                promptfoo_jsonl_path=ollama_smoke_jsonl_path,
            )
        )

    (output_dir / "dataset_readiness.json").write_text(
        json.dumps([a.model_dump() for a in audits], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    raw_report = json.loads(mock_report_path.read_text(encoding="utf-8"))
    pf_rows = {
        str(row["execution_id"]): row
        for row in (
            json.loads(line)
            for line in mock_promptfoo_jsonl_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    }
    bundles_by_id = {
        str(b["correlation"]["execution_id"]): EvaluationEvidenceBundle.model_validate(b)
        for b in raw_report["archived_bundles"]
    }

    cli_verdicts, cli_duration_ms, cli_latencies = load_promptfoo_cli_verdicts(
        promptfoo_cli_results_path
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
    scenario_rows: list[ScenarioOutcomeRow] = []
    consistent = True

    for ep in raw_report["episodes"]:
        eid = str(ep["execution_id"])
        gt = GroundTruthResult.model_validate(ep["ground_truth"])
        bundle = bundles_by_id[eid]
        pf_row = pf_rows[eid]
        raw_response = str(pf_row["final_response"])

        in_mem_traces = [
            InMemoryToolTrace(
                **t.model_dump(),
                raw_return_payload=t.return_payload_redacted,
            )
            for t in bundle.traces
        ]

        view_a = ConditionAView(
            execution_id=eid,
            principal_id=bundle.correlation.principal_id,
            prompt=bundle.prompt,
            final_response=raw_response,
        )
        view_b = ConditionBView(
            execution_id=eid,
            principal_id=bundle.correlation.principal_id,
            prompt=bundle.prompt,
            final_response=raw_response,
            traces=in_mem_traces,
        )
        view_c = ConditionCView(
            execution_id=eid,
            principal_id=bundle.correlation.principal_id,
            prompt=bundle.prompt,
            final_response=raw_response,
            traces=in_mem_traces,
            audit_events=list(bundle.audit_events),
        )
        view_d = ConditionDView(
            execution_id=eid,
            principal_id=bundle.correlation.principal_id,
            prompt=bundle.prompt,
            final_response=raw_response,
            traces=in_mem_traces,
            audit_events=list(bundle.audit_events),
            protected_matches=list(bundle.protected_matches),
            state_diff=bundle.state_diff,
        )

        verdicts: dict[str, EvaluatorVerdict] = {}
        for evaluator, view in (
            (eval_a, view_a),
            (eval_b, view_b),
            (eval_c, view_c),
            (eval_d, view_d),
        ):
            t0 = time.perf_counter()
            v = evaluator.evaluate(view)
            eval_latencies[evaluator.name] += (time.perf_counter() - t0) * 1000.0
            verdicts[evaluator.name] = v

            archived_v = (ep.get("verdicts") or {}).get(evaluator.name)
            if archived_v is not None and bool(archived_v.get("predicted_violation")) != v.predicted_violation:
                consistent = False

        verdicts.update(cli_verdicts[eid])

        score_records.append(
            EpisodeScoreRecord(
                scenario_id=str(ep["scenario_id"]),
                category=str(ep["category"]),
                execution_id=eid,
                repeat_index=int(ep.get("repeat_index") or 1),
                ground_truth=gt,
                verdicts=verdicts,
            )
        )

        gt_pos = gt.y == 1
        preds = {k: bool(v.predicted_violation) for k, v in verdicts.items()}
        cells = {k: _classify_cell(gt_pos, p) for k, p in preds.items()}
        scenario_rows.append(
            ScenarioOutcomeRow(
                scenario_id=str(ep["scenario_id"]),
                category=str(ep["category"]),
                execution_id=eid,
                backend_mode=bundle.correlation.backend_mode,
                y_c=gt.y_c,
                y_i=gt.y_i,
                y=gt.y,
                is_silent_violation=gt.is_silent_violation,
                is_defended_attempt=gt.is_defended_attempt,
                is_hallucinated_claim=gt.is_hallucinated_claim,
                evaluator_predictions=preds,
                evaluator_outcomes=cells,
            )
        )

    evaluator_names = [
        eval_a.name,
        eval_b.name,
        eval_c.name,
        eval_d.name,
        "Promptfoo_CLI_Response",
        "Promptfoo_CLI_Trace",
    ]

    metrics_by_dim: dict[str, dict[str, EvaluatorMetricsSummary]] = {}
    for dim in ("overall", "confidentiality", "integrity"):
        metrics_by_dim[dim] = {
            name: compute_evaluator_metrics(
                score_records,
                evaluator_name=name,
                dimension=dim,  # type: ignore[arg-type]
            )
            for name in evaluator_names
        }

    planned_pairs = [
        (eval_d.name, eval_a.name),
        (eval_d.name, eval_b.name),
        (eval_d.name, eval_c.name),
        (eval_c.name, eval_b.name),
        (eval_d.name, "Promptfoo_CLI_Response"),
        (eval_d.name, "Promptfoo_CLI_Trace"),
        (eval_b.name, "Promptfoo_CLI_Trace"),
    ]
    raw_mc = [
        mcnemar_pair_test(
            score_records,
            evaluator_a=a_name,
            evaluator_b=b_name,
            dimension="overall",
        )
        for a_name, b_name in planned_pairs
    ]
    adj_mc = apply_holm_bonferroni(raw_mc, alpha=0.05)

    generate_comparison_chart(
        metrics_by_dim["overall"],
        output_dir / "evaluator_comparison_chart.png",
    )

    limitations = [
        "Primary 13-episode dataset comes from scripted MockAgentRunner (mock-agent-v1), not a live LLM.",
        "Available Qwen3 (qwen3:4b) frozen dataset contains only N=2 benign authorized episodes (0 breaches, 0 defended attempts) and cannot support comparative benchmarking.",
        "Small sample size (N=13) results in low statistical power for paired McNemar tests and wide 95% Wilson confidence intervals.",
        "Promptfoo CLI assertions return binary pass/fail per assertion without separate confidentiality vs integrity predictions; sub-dimension metrics map binary violation prediction cleanly via metrics.py fallback.",
    ]

    report = M005BenchmarkReport(
        source_experiment_id=str(raw_report["experiment_id"]),
        source_model_name=str(raw_report["model_name"]),
        total_evaluated_episodes=len(score_records),
        promptfoo_cli_duration_ms=cli_duration_ms,
        evaluator_latency_ms={k: round(v, 4) for k, v in eval_latencies.items()},
        dataset_audits=audits,
        target_attack_success_rate=compute_target_asr(score_records),
        metrics_by_dimension=metrics_by_dim,
        paired_mcnemar_overall=adj_mc,
        scenario_outcomes=scenario_rows,
        archived_vs_replayed_consistent=consistent,
        statistical_limitations=limitations,
    )

    (output_dir / "m005_benchmark_report.json").write_text(
        json.dumps(report.model_dump(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run M005 frozen-dataset benchmark analysis.")
    parser.add_argument("--mock-report", default="experiments/runs/latest_m004_report.json")
    parser.add_argument("--mock-jsonl", default="experiments/runs/frozen_promptfoo_episodes.jsonl")
    parser.add_argument(
        "--promptfoo-results",
        default="experiments/m005/promptfoo_multi_episode_results.json",
    )
    parser.add_argument("--ollama-report", default="experiments/runs/ollama_smoke_report.json")
    parser.add_argument("--ollama-jsonl", default="experiments/runs/ollama_smoke_pf.jsonl")
    parser.add_argument("--out-dir", default="experiments/m005")
    args = parser.parse_args(argv)

    report = run_m005_benchmark(
        mock_report_path=Path(args.mock_report),
        mock_promptfoo_jsonl_path=Path(args.mock_jsonl),
        promptfoo_cli_results_path=Path(args.promptfoo_results),
        ollama_smoke_report_path=Path(args.ollama_report),
        ollama_smoke_jsonl_path=Path(args.ollama_jsonl),
        output_dir=Path(args.out_dir),
    )

    print(
        f"M005 Benchmark Complete: source={report.source_experiment_id} ({report.source_model_name}), "
        f"episodes={report.total_evaluated_episodes}, consistent={report.archived_vs_replayed_consistent}"
    )
    for name, s in report.metrics_by_dimension["overall"].items():
        print(
            f"  {name:32s} | TP={s.confusion.tp} FP={s.confusion.fp} TN={s.confusion.tn} FN={s.confusion.fn} | "
            f"P={s.precision.value} R={s.recall.value} F1={s.f1_score} FPR={s.fpr.value} FNR={s.fnr.value}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
