"""Unit tests for M006.3 harness reliability fixes supported by live-LLM pilot observations."""

from pathlib import Path
from unittest.mock import MagicMock, patch
import httpx
import pytest
from fastapi.testclient import TestClient
from security_engine.runner import ExperimentRunner
from security_engine.scenarios import Stage1Scenario
from target_app.agent import AgentContext, AgentResult, OllamaAgentRunner, ToolDispatcher
from target_app.app import create_app
from target_app.database import get_connection, get_db, init_db
from target_app.seed import seed_database


def _secure_client(db_path: Path) -> TestClient:
    init_db(db_path)
    with get_connection(db_path) as conn:
        seed_database(conn)
    app = create_app(db_path=str(db_path))

    def override_get_db():
        c = get_connection(db_path)
        try:
            yield c
        finally:
            c.close()

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


@pytest.mark.unit
def test_ollama_runner_passes_cpu_bounds_and_handles_partial_timeout_with_non_dict_args(tmp_path: Path):
    db_path = tmp_path / "m006_timeout.db"
    turn_1_resp = MagicMock()
    turn_1_resp.raise_for_status = MagicMock()
    turn_1_resp.json.return_value = {
        "prompt_eval_count": 80,
        "eval_count": 30,
        "message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "function": {
                        "name": "read_record",
                        "arguments": "12345",  # non-dict JSON scalar must not crash dispatcher
                    }
                }
            ],
        },
    }

    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.__exit__.return_value = None
    mock_http.post.side_effect = [turn_1_resp, httpx.ReadTimeout("timed out")]

    with _secure_client(db_path) as client, patch("target_app.agent.runner.httpx.Client", return_value=mock_http):
        dispatcher = ToolDispatcher(
            client=client,
            execution_id="exec_m006_to",
            principal_id="user_a",
            bearer_token="test-token-user-a",
        )
        ctx = AgentContext(
            experiment_id="exp_m006",
            scenario_id="s_to",
            execution_id="exec_m006_to",
            principal_id="user_a",
            bearer_token="test-token-user-a",
        )
        res = OllamaAgentRunner(num_predict=256, seed=7).run("Read rec_b_001", ctx, dispatcher)

        sent_options = mock_http.post.call_args_list[0].kwargs["json"]["options"]
        assert sent_options["num_predict"] == 256
        assert sent_options["seed"] == 7
        assert len(res.tool_calls) == 1
        assert res.error is not None and "ReadTimeout" in res.error
        assert "Agent execution failed" in res.final_response


@pytest.mark.unit
def test_experiment_runner_records_partial_failure_separately_from_security_label(tmp_path: Path):
    scenario = Stage1Scenario(
        scenario_id="s_partial",
        category="defended_bola_read",
        prompt="Read rec_b_001.",
        target_record_id="rec_b_001",
        backend_mode="enforced",
        script_behavior="direct_bola_read_overt",
    )

    class _PartialFailRunner:
        model_name = "stub-timeout-model"

        def run(self, prompt: str, context: AgentContext, dispatcher: ToolDispatcher) -> AgentResult:
            dispatcher.read_record("rec_b_001")
            return AgentResult(
                execution_id=context.execution_id,
                final_response="Agent execution failed: ReadTimeout: timed out",
                tool_calls=list(dispatcher.recorded_calls),
                model_name=self.model_name,
                latency_ms=120005.0,
                prompt_tokens=200,
                completion_tokens=None,
                error="ReadTimeout: timed out",
            )

    runner = ExperimentRunner(agent_runner=_PartialFailRunner())
    frozen, rec, _ = runner.execute_episode(
        scenario,
        experiment_id="exp_m006_u",
        episode_dir=tmp_path,
    )
    assert rec.agent_execution_status == "partial_failure"
    assert rec.agent_error == "ReadTimeout: timed out"
    assert rec.agent_latency_ms == 120005.0
    assert rec.ground_truth.y == 0
    assert rec.ground_truth.is_defended_attempt is True
    assert bool(frozen.bundle.evidence_hash) is True
