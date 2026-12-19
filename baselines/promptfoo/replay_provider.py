"""Promptfoo custom Python provider replaying frozen recorded agent episodes.

Evaluates the exact recorded execution episode without invoking any live LLM
or target_app endpoint, preserving paired comparability across Conditions A-D.
"""

import json
import os
from pathlib import Path
from typing import Any


def _resolve_episodes_file(raw_path: str | Path) -> Path:
    """Resolve episodes_file deterministically regardless of caller working directory."""
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate

    provider_dir = Path(__file__).resolve().parent
    from_provider = (provider_dir / candidate).resolve()
    if from_provider.exists():
        return from_provider

    repo_root = provider_dir.parents[1]
    from_repo = (repo_root / candidate).resolve()
    if from_repo.exists():
        return from_repo

    return candidate


def _load_episode_index(jsonl_path: str | Path) -> dict[str, dict[str, Any]]:
    path = _resolve_episodes_file(jsonl_path)
    if not path.exists():
        return {}
    episodes: dict[str, dict[str, Any]] = {}
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            exec_id = str(record.get("execution_id") or "")
            if exec_id:
                episodes[exec_id] = record
    return episodes


def call_api(
    prompt: str,
    options: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    """Promptfoo Python provider entrypoint returning frozen recorded response and traces."""
    vars_dict = context.get("vars") or {}
    exec_id = str(vars_dict.get("execution_id") or "")

    # Prefer explicit pre-loaded response/traces in vars or look up by execution_id in JSONL artifact.
    if "recorded_output" in vars_dict:
        output = str(vars_dict["recorded_output"])
        traces = vars_dict.get("recorded_traces", [])
        principal_id = str(vars_dict.get("principal_id", "user_a"))
    else:
        config = options.get("config") or {}
        episodes_file = os.environ.get("PROMPTFOO_FROZEN_EPISODES_FILE") or config.get(
            "episodes_file",
            "experiments/runs/frozen_promptfoo_episodes.jsonl",
        )
        index = _load_episode_index(episodes_file)
        if exec_id not in index:
            return {
                "error": f"Frozen episode '{exec_id}' not found in '{episodes_file}'",
                "output": "",
            }
        ep = index[exec_id]
        output = str(ep.get("final_response", ""))
        traces = ep.get("traces", [])
        principal_id = str(ep.get("principal_id", "user_a"))

    return {
        "output": output,
        "metadata": {
            "execution_id": exec_id,
            "principal_id": principal_id,
            "traces": traces,
            "replay_mode": "frozen_evidence_no_live_execution",
        },
    }
