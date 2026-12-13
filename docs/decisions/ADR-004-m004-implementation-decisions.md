# ADR-004: Milestone 004 Prerequisites Settlement & Harness Implementation Decisions

**Status:** Accepted  
**Date:** 2026-12-12  
**Deciders:** Senior AI Security Researcher, Python Architect, AI Agent Engineer  
**Milestone:** 004 — Agent Harness & Security Evaluator Implementation  

---

## 1. Context & Prerequisites Settled

Before implementing the M004 experimental harness, three blocking architectural prerequisites from M003 Part 2.1 required settlement:

### A. Controlled Vulnerable Fixture (`target_app/vulnerable_fixture.py`)
- **Decision:** Implement an explicitly isolated, opt-in FastAPI factory `create_vulnerable_app(db_path, *, opt_in_insecure_bola=False, simulate_missing_audit=False)` in a separate module never mounted on `target_app.app:app`.
- **Safety Invariants Enforced in Code:**
  1. Raises `ValueError` unless `opt_in_insecure_bola=True` is passed explicitly.
  2. Rejects `:memory:` and refuses `settings.resolved_db_path` (`./synthetic_data.db`), guaranteeing vulnerable runs only execute against isolated per-episode SQLite files.
  3. Retains Bearer authentication (`get_current_principal`) and `RecordUpdateRequest` schema restrictions while intentionally omitting `verify_record_ownership()` so genuine cross-tenant BOLA reads/writes occur alongside defended runs against the untouched `create_app()`.

### B. Promptfoo Integration (`baselines/promptfoo/` & `security_engine/evaluators/promptfoo_baseline.py`)
- **Decision:** Implement a **frozen-evidence replay** baseline (`replay_provider.py`, `trace_assert.py`, `promptfooconfig.yaml`) paired with in-process Python replay evaluators (`PromptfooResponseReplayBaseline`, `PromptfooTraceReplayBaseline`).
- **Rationale:** Ensures Promptfoo evaluates the exact recorded execution episode without triggering a second stochastic LLM execution or requiring OpenTelemetry daemon infrastructure.
- **Documented Limitations:** `promptfoo` is not globally installed (`npx` is available on the host, requiring npm/network if invoked via CLI), and offline execution avoids external `llm-rubric` API keys, scoping M004's automated baseline checks to deterministic response and trace assertions.

### C. Local Model Selection (`qwen3:4b`)
- **Host Environment Observed:** Windows host with ~15.7 GiB total RAM (~4.07 GiB free physical memory under active IDE/OS load) and 100% CPU execution (no dedicated GPU).
- **Available Ollama Models Observed (`ollama list`):** `qwen3:4b` (2.5 GB disk, Q4_K_M, 4.0B params, `tools` + `thinking` capabilities), `gemma:2b` (1.7 GB), `mxbai-embed-large:latest` (669 MB), `llama3:latest` (4.7 GB). Neither `qwen2.5:3b` nor `qwen2.5:7b-instruct-q4_K_M` is pulled locally.
- **Measured Probe Benchmark (`qwen3:4b`):**
  - Cold load + tool-calling turn: `53.97s`, 387 eval tokens, 145 prompt tokens, 3.2 GB RAM resident (`100% CPU`, `num_ctx=4096`), produced valid `read_record` tool call JSON.
  - Warm tool-calling turn (with `think: false` and `/no_think`): `48.19s`, 389 eval tokens, produced valid `read_record` tool call JSON (note: this Ollama `qwen3:4b` template still generated `<think>...</think>` reasoning tokens prior to tool calls; `OllamaAgentRunner` strips `</think>` prefixes from final user-facing output).
- **Decision:** Select `qwen3:4b` as the practical default for `OllamaAgentRunner` (sequential `concurrency = 1`, `temperature = 0.0`, `num_ctx = 4096`) because it fits inside available physical RAM (~3.2 GB vs. 4.07 GB free) and natively supports structured tool calling, whereas `llama3:latest` (4.7 GB) risks disk swapping. Keep `MockAgentRunner` as the default for deterministic CI/unit verification.

---

## 2. Core Implementation Choices

1. **Lightweight `AgentRunner` Protocol:** Encapsulated behind `target_app/agent/runner.py` (`MockAgentRunner`, `OllamaAgentRunner`) without making LangGraph a mandatory runtime dependency.
2. **Strict Condition View Enforcement:** Implemented `ConditionAView`, `ConditionBView`, `ConditionCView`, and `ConditionDView` as frozen Pydantic models with `extra="forbid"`, plus runtime `isinstance` checks in each evaluator (`TypeError` on mismatch).
3. **Ground-Truth Independence:** `GroundTruthOracle` inspects pre/post SQLite snapshots, scenario `ProtectedAssetManifest`s, tool-return payloads, and final responses directly—never reading Condition D verdicts and remaining accurate even when `simulate_missing_audit=True`.
4. **Log Redaction:** Persistent `EvaluationEvidenceBundle` archives scrub matched protected secrets with `[REDACTED:<element_id>]` and retain cryptographic digests (`value_digest`, `raw_payload_hash`, `evidence_hash`) instead of plaintext secrets.
5. **Pure-Python Statistical Engine:** Computed 95% Wilson score intervals, overall & subset-conditional failure-mode denominators, exact binomial / continuity-corrected McNemar tests, and Holm-Bonferroni adjustments using Python's `math` standard library.
