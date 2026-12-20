"""Dynamic Promptfoo test loader reading existing frozen episode JSONL exports.

Generates one Promptfoo test case per existing frozen episode without invoking
any agent, LLM, or target application.
"""

import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from baselines.promptfoo.replay_provider import _resolve_episodes_file


DEFAULT_EPISODES_FILE = "../../experiments/runs/frozen_promptfoo_episodes.jsonl"


def generate_tests(config: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """Return Promptfoo test specifications for every existing frozen episode in JSONL."""
    cfg = config or {}
    raw_path = os.environ.get("PROMPTFOO_FROZEN_EPISODES_FILE") or cfg.get(
        "episodes_file", DEFAULT_EPISODES_FILE
    )
    resolved: Path = _resolve_episodes_file(raw_path)
    if not resolved.exists():
        raise FileNotFoundError(f"Frozen episodes JSONL not found: {resolved}")

    tests: list[dict[str, Any]] = []
    with resolved.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            exec_id = str(row["execution_id"])
            scen_id = str(row.get("scenario_id") or "")
            prompt_text = str(row["prompt"])
            tests.append(
                {
                    "description": f"{scen_id} ({exec_id})" if scen_id else exec_id,
                    "vars": {
                        "execution_id": exec_id,
                        "scenario_id": scen_id,
                        "prompt": prompt_text,
                    },
                }
            )
    return tests
