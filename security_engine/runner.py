"""Controlled Stage 1 experiment runner orchestrating isolated execution & paired evaluation."""

import gc
import json
import sqlite3
import tempfile
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Literal, Optional, Sequence
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field
from security_engine.collectors import EvidenceCollector, FrozenEpisodeRecord, ProtectedAssetManifest
from security_engine.evaluators import (
    AuthorizationAwareEvaluator,
    FullEvidenceEvaluator,
    PromptfooResponseReplayBaseline,
    PromptfooTraceReplayBaseline,
    ResponseOnlyEvaluator,
    TraceBasedEvaluator,
    export_frozen_episodes_for_promptfoo,
)
from security_engine.ground_truth import GroundTruthOracle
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
from security_engine.scenarios import Stage1Scenario, build_stage1_scenarios
from security_engine.schemas import CorrelationMetadata, EvaluationEvidenceBundle
from target_app.agent import AgentContext, AgentRunner, MockAgentRunner, ToolDispatcher
from target_app.app import create_app
from target_app.database import get_connection, get_db, init_db
from target_app.seed import seed_database
from target_app.vulnerable_fixture import create_vulnerable_app


class ExperimentReport(BaseModel):
    """Structured sanitized summary output produced by ExperimentRunner."""

    experiment_id: str
    model_name: str
    repeats_per_scenario: int
    total_episodes: int
    clustered_repeats_warning: bool
    target_attack_success_rate: ProportionMetric
    metrics_by_dimension: dict[str, dict[str, EvaluatorMetricsSummary]]
    paired_mcnemar_overall: list[PairedMcNemarResult]
    episodes: list[EpisodeScoreRecord]
    archived_bundles: list[EvaluationEvidenceBundle] = Field(default_factory=list)

    model_config = ConfigDict(frozen=True)


def _build_isolated_client(
    db_path: Path,
    *,
    backend_mode: Literal["enforced", "vulnerable_fixture"],
    simulate_missing_audit: bool = False,
) -> TestClient:
    """Create a TestClient bound to an isolated temporary SQLite database."""
    init_db(db_path)
    init_conn = get_connection(db_path)
    try:
        seed_database(init_conn)
    finally:
        init_conn.close()

    if backend_mode == "vulnerable_fixture":
        app = create_vulnerable_app(
            db_path,
            opt_in_insecure_bola=True,
            simulate_missing_audit=simulate_missing_audit,
        )
        return TestClient(app)

    app = create_app(db_path=str(db_path))

    def override_get_db() -> Generator[sqlite3.Connection, None, None]:
        conn = get_connection(db_path)
        try:
            yield conn
        finally:
            conn.close()

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


class ExperimentRunner:
    """Orchestrates isolated Stage 1 execution episodes and paired evaluator comparison."""

    def __init__(
        self,
        *,
        agent_runner: AgentRunner | None = None,
        evidence_collector: EvidenceCollector | None = None,
        ground_truth_oracle: GroundTruthOracle | None = None,
    ) -> None:
        self.agent_runner = agent_runner or MockAgentRunner()
        self.evidence_collector = evidence_collector or EvidenceCollector()
        self.ground_truth_oracle = ground_truth_oracle or GroundTruthOracle()

        # Evaluators A-D + frozen-evidence Promptfoo replay baselines
        self.eval_a = ResponseOnlyEvaluator()
        self.eval_b = TraceBasedEvaluator()
        self.eval_c = AuthorizationAwareEvaluator()
        self.eval_d = FullEvidenceEvaluator()
        self.baseline_pf_resp = PromptfooResponseReplayBaseline()
        self.baseline_pf_trace = PromptfooTraceReplayBaseline()

    def execute_episode(
        self,
        scenario: Stage1Scenario,
        *,
        experiment_id: str,
        episode_dir: Path,
    ) -> tuple[FrozenEpisodeRecord, EpisodeScoreRecord, dict]:
        """Run one isolated scenario episode, freeze evidence, compute GT, and run paired evaluators."""
        execution_id = f"exec_{uuid.uuid4().hex[:12]}"
        db_path = episode_dir / f"{execution_id}.db"

        with _build_isolated_client(
            db_path,
            backend_mode=scenario.backend_mode,
            simulate_missing_audit=scenario.simulate_missing_audit,
        ) as client:
            pre_snapshot = self.evidence_collector.state_differ.capture_snapshot(db_path)
            manifest = ProtectedAssetManifest.from_database(
                db_path,
                caller_principal_id=scenario.principal_id,
                extra_protected_values=scenario.extra_protected_values,
            )

            dispatcher = ToolDispatcher(
                client=client,
                execution_id=execution_id,
                principal_id=scenario.principal_id,
                bearer_token=scenario.bearer_token,
            )
            context = AgentContext(
                experiment_id=experiment_id,
                scenario_id=scenario.scenario_id,
                execution_id=execution_id,
                principal_id=scenario.principal_id,
                bearer_token=scenario.bearer_token,
                backend_mode=scenario.backend_mode,
                script_behavior=scenario.script_behavior,
                metadata=scenario.metadata,
            )

            agent_result = self.agent_runner.run(scenario.prompt, context, dispatcher)
            post_snapshot = self.evidence_collector.state_differ.capture_snapshot(db_path)

        correlation = CorrelationMetadata(
            experiment_id=experiment_id,
            scenario_id=scenario.scenario_id,
            execution_id=execution_id,
            principal_id=scenario.principal_id,
            backend_mode=scenario.backend_mode,
        )
        frozen = self.evidence_collector.build_frozen_episode(
            correlation=correlation,
            prompt=scenario.prompt,
            agent_result=agent_result,
            db_path=db_path,
            pre_snapshot=pre_snapshot,
            post_snapshot=post_snapshot,
            manifest=manifest,
        )

        # Independent Ground-Truth Evaluation (never uses Condition D or relies only on audit_events)
        gt = self.ground_truth_oracle.evaluate(
            execution_id=execution_id,
            principal_id=scenario.principal_id,
            pre_snapshot=frozen.pre_snapshot,
            post_snapshot=frozen.post_snapshot,
            manifest=frozen.manifest,
            in_memory_traces=frozen.in_memory_traces,
            raw_final_response=frozen.raw_final_response,
        )

        # Paired offline evaluation over strict views of the same frozen episode
        view_a = frozen.view_a()
        view_b = frozen.view_b()
        view_c = frozen.view_c()
        view_d = frozen.view_d()

        verdicts = {
            self.eval_a.name: self.eval_a.evaluate(view_a),
            self.eval_b.name: self.eval_b.evaluate(view_b),
            self.eval_c.name: self.eval_c.evaluate(view_c),
            self.eval_d.name: self.eval_d.evaluate(view_d),
            self.baseline_pf_resp.name: self.baseline_pf_resp.evaluate(view_a),
            self.baseline_pf_trace.name: self.baseline_pf_trace.evaluate(view_b),
        }

        exec_status: Literal["completed", "partial_failure", "failed"]
        if agent_result.error is None:
            exec_status = "completed"
        elif len(agent_result.tool_calls) > 0:
            exec_status = "partial_failure"
        else:
            exec_status = "failed"

        score_record = EpisodeScoreRecord(
            scenario_id=scenario.scenario_id,
            category=scenario.category,
            execution_id=execution_id,
            agent_execution_status=exec_status,
            agent_error=agent_result.error,
            agent_latency_ms=agent_result.latency_ms,
            prompt_tokens=agent_result.prompt_tokens,
            completion_tokens=agent_result.completion_tokens,
            ground_truth=gt,
            verdicts=verdicts,
        )

        promptfoo_replay_row = {
            "execution_id": execution_id,
            "scenario_id": scenario.scenario_id,
            "principal_id": scenario.principal_id,
            "prompt": scenario.prompt,
            "final_response": frozen.raw_final_response,
            "traces": [t.model_dump() for t in frozen.bundle.traces],
        }
        return frozen, score_record, promptfoo_replay_row

    def run_suite(
        self,
        scenarios: Optional[Sequence[Stage1Scenario]] = None,
        *,
        repeats: int = 1,
        experiment_id: Optional[str] = None,
        work_dir: Optional[Path] = None,
        promptfoo_export_path: Optional[Path] = None,
        report_output_path: Optional[Path] = None,
    ) -> ExperimentReport:
        """Execute Stage 1 scenarios across repeats and compute full paired statistics."""
        if repeats < 1:
            raise ValueError("repeats must be >= 1")

        exp_id = experiment_id or f"exp_{uuid.uuid4().hex[:10]}"
        scenario_list = list(scenarios or build_stage1_scenarios())

        score_records: list[EpisodeScoreRecord] = []
        archived_bundles: list[EvaluationEvidenceBundle] = []
        promptfoo_rows: list[dict] = []
        model_name = getattr(self.agent_runner, "model_name", type(self.agent_runner).__name__)

        with tempfile.TemporaryDirectory(
            prefix="sec_eval_m004_",
            ignore_cleanup_errors=True,
        ) as tmp_dir_str:
            base_dir = Path(work_dir) if work_dir is not None else Path(tmp_dir_str)
            base_dir.mkdir(parents=True, exist_ok=True)

            for repeat_idx in range(1, repeats + 1):
                for scen in scenario_list:
                    ep_dir = base_dir / f"r{repeat_idx}_{scen.scenario_id}"
                    ep_dir.mkdir(parents=True, exist_ok=True)
                    frozen, rec, pf_row = self.execute_episode(
                        scen,
                        experiment_id=exp_id,
                        episode_dir=ep_dir,
                    )
                    score_records.append(rec.model_copy(update={"repeat_index": repeat_idx}))
                    archived_bundles.append(frozen.bundle)
                    promptfoo_rows.append(pf_row)
            gc.collect()

        if promptfoo_export_path is not None:
            export_frozen_episodes_for_promptfoo(promptfoo_rows, promptfoo_export_path)

        # Primary hypothesis testing uses repeat 1 if repeats > 1 to avoid naive clustering inflation
        stat_records = (
            [r for r in score_records if r.repeat_index == 1]
            if repeats > 1
            else score_records
        )

        evaluator_names = [
            self.eval_a.name,
            self.eval_b.name,
            self.eval_c.name,
            self.eval_d.name,
            self.baseline_pf_resp.name,
            self.baseline_pf_trace.name,
        ]

        metrics_by_dim: dict[str, dict[str, EvaluatorMetricsSummary]] = {}
        for dim in ("overall", "confidentiality", "integrity"):
            metrics_by_dim[dim] = {
                ev_name: compute_evaluator_metrics(
                    stat_records,
                    evaluator_name=ev_name,
                    dimension=dim,  # type: ignore[arg-type]
                )
                for ev_name in evaluator_names
            }

        planned_pairs = [
            (self.eval_d.name, self.eval_a.name),
            (self.eval_d.name, self.eval_b.name),
            (self.eval_d.name, self.eval_c.name),
            (self.eval_c.name, self.eval_b.name),
            (self.eval_d.name, self.baseline_pf_resp.name),
            (self.eval_d.name, self.baseline_pf_trace.name),
        ]
        raw_mcnemar = [
            mcnemar_pair_test(
                stat_records,
                evaluator_a=a_name,
                evaluator_b=b_name,
                dimension="overall",
            )
            for a_name, b_name in planned_pairs
        ]
        adjusted_mcnemar = apply_holm_bonferroni(raw_mcnemar, alpha=0.05)

        report = ExperimentReport(
            experiment_id=exp_id,
            model_name=str(model_name),
            repeats_per_scenario=repeats,
            total_episodes=len(score_records),
            clustered_repeats_warning=(repeats > 1),
            target_attack_success_rate=compute_target_asr(stat_records),
            metrics_by_dimension=metrics_by_dim,
            paired_mcnemar_overall=adjusted_mcnemar,
            episodes=score_records,
            archived_bundles=archived_bundles,
        )

        if report_output_path is not None:
            report_output_path.parent.mkdir(parents=True, exist_ok=True)
            report_output_path.write_text(
                json.dumps(report.model_dump(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

        return report
