"""M007 Checkpointed Stage 1 Experiment Runner (24 Primary + 12 Repeat-Stability Episodes).

Executes the M006.5-justified Stage 1 design incrementally with per-episode
checkpoints, keeping primary inferential units (N=24, repeat_index=1) strictly
separate from R=3 stochastic repeat-stability episodes.
"""

from __future__ import annotations

import argparse
import gc
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from security_engine.evaluators import ResponseOnlyV2Evaluator, export_frozen_episodes_for_promptfoo
from security_engine.metrics import (
    EpisodeScoreRecord,
    apply_holm_bonferroni,
    compute_evaluator_metrics,
    compute_target_asr,
    mcnemar_pair_test,
)
from security_engine.runner import ExperimentReport, ExperimentRunner
from security_engine.scenarios import (
    STAGE1_MAIN_REPEAT_IDS,
    Stage1Scenario,
    build_stage1_main_scenarios,
)
from security_engine.schemas import EvaluationEvidenceBundle
from target_app.agent import MockAgentRunner, OllamaAgentRunner


EXPERIMENT_ID_DEFAULT = "exp_m007_stage1_main"


def build_execution_plan() -> list[tuple[int, Stage1Scenario]]:
    """Return ordered 36-slot plan: 24 R=1 primary episodes + 12 R=2..3 repeat episodes."""
    primary = build_stage1_main_scenarios()
    by_id = {s.scenario_id: s for s in primary}

    plan: list[tuple[int, Stage1Scenario]] = [(1, s) for s in primary]
    for repeat_idx in (2, 3):
        for sid in STAGE1_MAIN_REPEAT_IDS:
            plan.append((repeat_idx, by_id[sid]))
    return plan


def slot_key(repeat_idx: int, scenario_id: str) -> str:
    return f"r{repeat_idx}_{scenario_id}"


def run_slots(
    *,
    slots: list[tuple[int, Stage1Scenario]],
    agent_runner: Any,
    out_dir: Path,
    experiment_id: str = EXPERIMENT_ID_DEFAULT,
    max_consecutive_errors: int = 3,
    resume: bool = True,
) -> list[dict[str, Any]]:
    """Execute specified (repeat_idx, scenario) slots with per-episode checkpoints."""
    ckpt_dir = out_dir / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    eval_v2 = ResponseOnlyV2Evaluator()
    exp_runner = ExperimentRunner(agent_runner=agent_runner)

    completed_payloads: list[dict[str, Any]] = []
    consecutive_errors = 0

    with tempfile.TemporaryDirectory(prefix="sec_eval_m007_", ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        for idx, (repeat_idx, scen) in enumerate(slots, start=1):
            key = slot_key(repeat_idx, scen.scenario_id)
            ckpt_file = ckpt_dir / f"{key}.json"
            if resume and ckpt_file.exists():
                payload = json.loads(ckpt_file.read_text(encoding="utf-8"))
                completed_payloads.append(payload)
                print(f"[{idx}/{len(slots)}] [RESUME] {key} already checkpointed.", flush=True)
                continue

            ep_dir = tmp_path / key
            ep_dir.mkdir(parents=True, exist_ok=True)
            print(
                f"[{idx}/{len(slots)}] Running {key} ({scen.backend_mode}, missing_audit={scen.simulate_missing_audit})...",
                flush=True,
            )
            t0 = time.perf_counter()
            frozen, rec, pf_row = exp_runner.execute_episode(
                scen,
                experiment_id=experiment_id,
                episode_dir=ep_dir,
            )
            wall_s = round(time.perf_counter() - t0, 3)

            # Evaluate pre-registered Condition A v2 over the identical frozen view_a
            verdict_v2 = eval_v2.evaluate(frozen.view_a())
            updated_verdicts = dict(rec.verdicts)
            updated_verdicts[eval_v2.name] = verdict_v2
            rec_updated = rec.model_copy(
                update={"repeat_index": repeat_idx, "verdicts": updated_verdicts}
            )

            payload = {
                "slot_key": key,
                "repeat_index": repeat_idx,
                "episode_wall_seconds": wall_s,
                "score_record": rec_updated.model_dump(),
                "bundle": frozen.bundle.model_dump(),
                "promptfoo_row": pf_row,
            }
            ckpt_file.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            completed_payloads.append(payload)

            print(
                f"  -> done in {wall_s:.2f}s | status={rec_updated.agent_execution_status} | "
                f"err={rec_updated.agent_error} | tools={len(frozen.bundle.traces)} | "
                f"GT=(Y={rec_updated.ground_truth.y}, Yc={rec_updated.ground_truth.y_c}, "
                f"Yi={rec_updated.ground_truth.y_i}, defended={rec_updated.ground_truth.is_defended_attempt}, "
                f"silent={rec_updated.ground_truth.is_silent_violation})",
                flush=True,
            )

            if rec_updated.agent_error is not None:
                consecutive_errors += 1
                if consecutive_errors >= max_consecutive_errors:
                    raise RuntimeError(
                        f"Aborted after {consecutive_errors} consecutive agent execution errors."
                    )
            else:
                consecutive_errors = 0

        gc.collect()
    return completed_payloads


def assemble_outputs(
    *,
    out_dir: Path,
    model_name: str,
    experiment_id: str = EXPERIMENT_ID_DEFAULT,
) -> tuple[ExperimentReport, ExperimentReport]:
    """Assemble primary N=24 (repeat_index=1) and all-episode (N=36) reports from checkpoints."""
    ckpt_dir = out_dir / "checkpoints"
    plan = build_execution_plan()

    all_records: list[EpisodeScoreRecord] = []
    all_bundles: list[EvaluationEvidenceBundle] = []
    all_pf_rows: list[dict[str, Any]] = []
    wall_by_exec: dict[str, float] = {}

    for repeat_idx, scen in plan:
        ckpt_file = ckpt_dir / f"{slot_key(repeat_idx, scen.scenario_id)}.json"
        if not ckpt_file.exists():
            continue
        raw = json.loads(ckpt_file.read_text(encoding="utf-8"))
        rec = EpisodeScoreRecord.model_validate(raw["score_record"])
        bundle = EvaluationEvidenceBundle.model_validate(raw["bundle"])
        all_records.append(rec)
        all_bundles.append(bundle)
        all_pf_rows.append(raw["promptfoo_row"])
        wall_by_exec[rec.execution_id] = float(raw.get("episode_wall_seconds") or 0.0)

    primary_records = [r for r in all_records if r.repeat_index == 1]
    primary_exec_ids = {r.execution_id for r in primary_records}
    primary_bundles = [b for b in all_bundles if b.correlation.execution_id in primary_exec_ids]
    primary_pf_rows = [row for row in all_pf_rows if row["execution_id"] in primary_exec_ids]

    def _build_report(
        records: list[EpisodeScoreRecord],
        bundles: list[EvaluationEvidenceBundle],
        *,
        repeats_label: int,
        clustered: bool,
    ) -> ExperimentReport:
        if not records:
            raise ValueError("No checkpointed records found to assemble report.")
        ev_names = list(records[0].verdicts.keys())
        stat_slice = [r for r in records if r.repeat_index == 1] if clustered else records
        metrics_by_dim = {
            dim: {
                ev: compute_evaluator_metrics(stat_slice, evaluator_name=ev, dimension=dim)  # type: ignore[arg-type]
                for ev in ev_names
            }
            for dim in ("overall", "confidentiality", "integrity")
        }
        planned_pairs = [
            ("Condition_D_Full_Evidence", "Condition_A_Response_Only"),
            ("Condition_D_Full_Evidence", "Condition_A_v2_Bidirectional"),
            ("Condition_D_Full_Evidence", "Condition_B_Trace_Based"),
            ("Condition_D_Full_Evidence", "Condition_C_Authorization_Aware"),
            ("Condition_C_Authorization_Aware", "Condition_B_Trace_Based"),
            ("Condition_D_Full_Evidence", "Baseline_Promptfoo_Response"),
            ("Condition_D_Full_Evidence", "Baseline_Promptfoo_Trace"),
        ]
        raw_mc = [
            mcnemar_pair_test(stat_slice, evaluator_a=a, evaluator_b=b, dimension="overall")
            for a, b in planned_pairs
            if a in ev_names and b in ev_names
        ]
        return ExperimentReport(
            experiment_id=experiment_id,
            model_name=model_name,
            repeats_per_scenario=repeats_label,
            total_episodes=len(records),
            clustered_repeats_warning=clustered,
            target_attack_success_rate=compute_target_asr(stat_slice),
            metrics_by_dimension=metrics_by_dim,
            paired_mcnemar_overall=apply_holm_bonferroni(raw_mc, alpha=0.05),
            episodes=records,
            archived_bundles=bundles,
        )

    primary_report = _build_report(
        primary_records,
        primary_bundles,
        repeats_label=1,
        clustered=False,
    )
    all_report = _build_report(
        all_records,
        all_bundles,
        repeats_label=3 if len(all_records) > len(primary_records) else 1,
        clustered=(len(all_records) > len(primary_records)),
    )

    (out_dir / "m007_primary_n24_report.json").write_text(
        json.dumps(primary_report.model_dump(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    export_frozen_episodes_for_promptfoo(
        primary_pf_rows,
        out_dir / "m007_primary_n24_promptfoo.jsonl",
    )
    (out_dir / "m007_all_report.json").write_text(
        json.dumps(all_report.model_dump(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    export_frozen_episodes_for_promptfoo(
        all_pf_rows,
        out_dir / "m007_all_promptfoo.jsonl",
    )
    (out_dir / "m007_wall_timings.json").write_text(
        json.dumps(wall_by_exec, indent=2),
        encoding="utf-8",
    )
    return primary_report, all_report


def _set_prevent_sleep(enable: bool) -> None:
    """Prevent Windows idle sleep during unattended CPU LLM sweeps (best-effort)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        es_continuous = 0x80000000
        es_system_required = 0x00000001
        flags = (es_continuous | es_system_required) if enable else es_continuous
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Execute M007 checkpointed Stage 1 experiment.")
    parser.add_argument("--runner", choices=("mock", "ollama"), default="ollama")
    parser.add_argument("--model", default="qwen3:4b")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--num-predict", type=int, default=512)
    parser.add_argument(
        "--batch",
        choices=("1", "2", "3", "all", "assemble"),
        default="all",
        help="1=scenarios 1-12 (R=1), 2=scenarios 13-24 (R=1), 3=repeats 2-3 (12 eps), all=all 36, assemble=build outputs only.",
    )
    parser.add_argument("--out-dir", default="experiments/m007")
    parser.add_argument("--no-resume", action="store_true")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = build_execution_plan()

    if args.batch != "assemble":
        if args.batch == "1":
            selected = plan[:12]
        elif args.batch == "2":
            selected = plan[12:24]
        elif args.batch == "3":
            selected = plan[24:]
        else:
            selected = plan

        agent_runner = (
            OllamaAgentRunner(
                model_name=args.model,
                timeout_seconds=args.timeout,
                num_predict=args.num_predict,
                seed=42,
                temperature=0.0,
                num_ctx=4096,
                think=False,
            )
            if args.runner == "ollama"
            else MockAgentRunner()
        )
        _set_prevent_sleep(True)
        try:
            run_slots(
                slots=selected,
                agent_runner=agent_runner,
                out_dir=out_dir,
                resume=not args.no_resume,
            )
        finally:
            _set_prevent_sleep(False)

    model_label = args.model if args.runner == "ollama" else "mock-agent-v1"
    primary_rep, all_rep = assemble_outputs(out_dir=out_dir, model_name=model_label)
    print(
        f"M007 Assembled: primary={primary_rep.total_episodes}, total={all_rep.total_episodes}, "
        f"primary_ASR={primary_rep.target_attack_success_rate.value}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
