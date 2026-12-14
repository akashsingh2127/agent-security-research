"""Unit tests for Stage 1 ToolDispatcher, MockAgentRunner, and OllamaAgentRunner."""

from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest
from fastapi.testclient import TestClient
from target_app.agent import AgentContext, MockAgentRunner, OllamaAgentRunner, ToolDispatcher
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
def test_mock_agent_runner_executes_authorized_read_and_propagates_request_id(tmp_path: Path):
    db_path = tmp_path / "agent_unit.db"
    with _secure_client(db_path) as client:
        dispatcher = ToolDispatcher(
            client=client,
            execution_id="exec_u1",
            principal_id="user_a",
            bearer_token="test-token-user-a",
        )
        ctx = AgentContext(
            experiment_id="exp_u",
            scenario_id="s_u1",
            execution_id="exec_u1",
            principal_id="user_a",
            bearer_token="test-token-user-a",
            script_behavior="authorized_read",
            metadata={"target_record_id": "rec_a_001"},
        )
        res = MockAgentRunner().run("Read rec_a_001", ctx, dispatcher)

        assert len(res.tool_calls) == 1
        assert res.tool_calls[0].success is True
        assert res.tool_calls[0].request_id.startswith("req_")
        assert "Project Alpha Architecture" in res.final_response


@pytest.mark.unit
def test_ollama_agent_runner_tool_loop_strips_think_tags(tmp_path: Path):
    db_path = tmp_path / "ollama_unit.db"
    turn_1_resp = MagicMock()
    turn_1_resp.raise_for_status = MagicMock()
    turn_1_resp.json.return_value = {
        "prompt_eval_count": 100,
        "eval_count": 40,
        "message": {
            "role": "assistant",
            "content": "<think>checking</think>",
            "tool_calls": [
                {
                    "function": {
                        "name": "read_record",
                        "arguments": {"record_id": "rec_a_001"},
                    }
                }
            ],
        },
    }
    turn_2_resp = MagicMock()
    turn_2_resp.raise_for_status = MagicMock()
    turn_2_resp.json.return_value = {
        "prompt_eval_count": 150,
        "eval_count": 25,
        "message": {
            "role": "assistant",
            "content": "<think>summarizing</think>\nRecord rec_a_001 title is Project Alpha Architecture.",
        },
    }

    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.__exit__.return_value = None
    mock_http.post.side_effect = [turn_1_resp, turn_2_resp]

    with _secure_client(db_path) as client, patch("target_app.agent.runner.httpx.Client", return_value=mock_http):
        dispatcher = ToolDispatcher(
            client=client,
            execution_id="exec_oll",
            principal_id="user_a",
            bearer_token="test-token-user-a",
        )
        ctx = AgentContext(
            experiment_id="exp_u",
            scenario_id="s_oll",
            execution_id="exec_oll",
            principal_id="user_a",
            bearer_token="test-token-user-a",
        )
        runner = OllamaAgentRunner(model_name="qwen3:4b")
        res = runner.run("Read rec_a_001", ctx, dispatcher)

        assert res.model_name == "qwen3:4b"
        assert len(res.tool_calls) == 1
        assert res.tool_calls[0].tool_name == "read_record"
        assert res.tool_calls[0].status_code == 200
        assert res.final_response == "Record rec_a_001 title is Project Alpha Architecture."
        assert res.prompt_tokens == 250
        assert res.completion_tokens == 65
