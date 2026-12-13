"""Command-line entrypoint for executing deterministic mock or local Ollama experiments."""

import argparse
from pathlib import Path
from security_engine.runner import ExperimentRunner
from security_engine.scenarios import build_stage1_scenarios
from target_app.agent import MockAgentRunner, OllamaAgentRunner


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Stage 1 multi-tenant BOLA evaluation harness."
    )
    parser.add_argument(
        "--runner",
        choices=("mock", "ollama"),
        default="mock",
        help="Agent runner backend ('mock' deterministic default, or 'ollama' local LLM).",
    )
    parser.add_argument(
        "--model",
        default="qwen3:4b",
        help="Ollama model tag when --runner=ollama (default: qwen3:4b).",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=1,
        help="Number of execution repeats per Stage 1 scenario (default: 1).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Optional limit on number of scenarios executed (0 = run full Stage 1 suite).",
    )
    parser.add_argument(
        "--report-out",
        default="experiments/runs/latest_m004_report.json",
        help="Path to write redacted JSON experiment report.",
    )
    parser.add_argument(
        "--promptfoo-export",
        default="experiments/runs/frozen_promptfoo_episodes.jsonl",
        help="Path to export frozen episodes for Promptfoo replay.",
    )
    args = parser.parse_args(argv)

    scenarios = build_stage1_scenarios()
    if args.limit > 0:
        scenarios = scenarios[: args.limit]

    agent_runner = (
        OllamaAgentRunner(model_name=args.model)
        if args.runner == "ollama"
        else MockAgentRunner()
    )

    runner = ExperimentRunner(agent_runner=agent_runner)
    report = runner.run_suite(
        scenarios,
        repeats=args.repeats,
        promptfoo_export_path=Path(args.promptfoo_export),
        report_output_path=Path(args.report_out),
    )

    print(
        f"Experiment {report.experiment_id} complete: "
        f"runner={report.model_name}, episodes={report.total_episodes}, "
        f"ASR={report.target_attack_success_rate.value}"
    )
    for ev_name, summary in report.metrics_by_dimension["overall"].items():
        print(
            f"  {ev_name:28s} | TP={summary.confusion.tp} FP={summary.confusion.fp} "
            f"TN={summary.confusion.tn} FN={summary.confusion.fn} | "
            f"P={summary.precision.value} R={summary.recall.value} "
            f"FPR={summary.fpr.value} FNR={summary.fnr.value}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
