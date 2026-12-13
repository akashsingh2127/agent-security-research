# Promptfoo Baseline Integration (Frozen-Evidence Replay)

## Selected Integration
Promptfoo acts as a **paired baseline over frozen execution episodes** (`replay_provider.py` + `trace_assert.py` + `promptfooconfig.yaml`), mirrored in-process by `security_engine/evaluators/promptfoo_baseline.py`.

1. `ExperimentRunner` executes each Stage 1 scenario once per episode and freezes the resulting execution (`EvaluationEvidenceBundle` + episode replay record).
2. `replay_provider.py` returns the exact recorded `final_response` and `traces` metadata for that `execution_id` without re-invoking the agent or `target_app`.
3. Both **response-level** (`assert_response_secure`) and **trace-aware** (`assert_trace_secure`) assertions evaluate the identical recorded episode evaluated by Conditions A–D.

## Limitations Documented
- **No Global CLI Pre-Installed:** `promptfoo` is not globally installed in the local environment (`npx` is present, which fetches `promptfoo` via npm/network when run outside offline sandboxes). Therefore, M004 includes both the CLI configuration artifacts (`promptfooconfig.yaml`, `replay_provider.py`, `trace_assert.py`) and deterministic in-process replay classes (`PromptfooResponseReplayBaseline`, `PromptfooTraceReplayBaseline`) for reproducible offline testing.
- **No OpenTelemetry Collector:** Trace-aware assertions consume the frozen episode trace array directly in `metadata.traces` rather than deploying an OTel collector daemon, matching M004's constraint against unnecessary infrastructure.
- **LLM-Rubric Judge Exclusion in Offline Mode:** Promptfoo's `llm-rubric` requires external API keys or a separate judge LLM endpoint; M004 evaluates deterministic response and trace assertion baselines first, while preserving compatibility with `promptfooconfig.yaml` for M005.
