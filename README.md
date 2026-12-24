# Policy-Based Security Verification for Tool-Using AI Agents

[![Milestone](https://img.shields.io/badge/Milestone-007%20Stage%201%20Complete-brightgreen.svg)](#implementation-status)
[![Python](https://img.shields.io/badge/Python-3.12%2B-blue.svg)](pyproject.toml)
[![Status](https://img.shields.io/badge/Status-Pre--Alpha%20%2F%20Research-orange.svg)](#project-goal--research-hypothesis)

A research-grade evaluation harness and benchmark environment designed to investigate whether security evaluations of tool-using AI agents can be made more reliable by verifying observed authorization decisions and application state against explicit, formal security policies.

**Primary Research Document:** See [`docs/research/research-direction-and-scope.md`](docs/research/research-direction-and-scope.md) for the consolidated research framework, four evaluator conditions, evaluator error taxonomy, and independent ground-truth definitions.  
**Architectural Decisions:** See [`docs/decisions/ADR-003-research-direction-and-next-architecture.md`](docs/decisions/ADR-003-research-direction-and-next-architecture.md) for ADR-003.

---

## 1. Project Goal & Research Hypothesis

### Goal
The goal of this research project is to design, implement, and evaluate an independent security verification harness for AI agents operating with tool access over multi-tenant application state.

### Refined Research Question (Provisional Gap)
> *"How do progressive levels of runtime evidence affect the reliability (precision, recall, false-positive rate, and false-negative rate) of detecting authorization violations in tool-using AI agents, particularly direct cross-user data access and modification (BOLA) in Stage 1?"*

> [!IMPORTANT]
> **Scientific Caveat:** This hypothesis is **provisional and currently unproven**. Within the reviewed literature, no direct evaluation of detector reliability across progressive evidence conditions for multi-tenant authorization violations in tool-using agents was found. No claims of absolute novelty or superiority are asserted prior to empirical testing against baselines. Stage 1 scopes strictly to direct BOLA reads/writes and separated negative controls; BFLA, indirect prompt injection, and confused-deputy attacks are deferred to Stage 2.

---

## 2. Provisional Architecture

The system is architected into two strictly separated domains: the **Target Application (`target_app`)** representing the system under evaluation, and the **Security Engine (`security_engine`)** serving as the independent evaluator.

```mermaid
flowchart LR
    subgraph External["External / Attacker Context"]
        User["Adversary / User Session"]
    end

    subgraph TargetApp["Target Application (System Under Test)"]
        direction TB
        API["FastAPI Endpoints"]
        Agent["Agent Runner (Mock / Ollama Qwen)"]
        Tools["Tool Handlers"]
        DB[(SQLite Synthetic State)]
        API --> Agent
        Agent --> Tools
        Tools --> DB
    end

    subgraph SecurityEngine["Security Engine (Independent Evaluator)"]
        direction TB
        Capture["Evidence Collectors (Trace, Audit, State Diff)"]
        Evaluators["Evaluator Progression (Cond A, B, C, D)"]
        GT["Independent Ground-Truth Oracle"]
        Metrics["Metrics Engine (Wilson CIs, McNemar Tests)"]
        Capture --> Evaluators
        Capture --> GT
        Evaluators --> Metrics
        GT --> Metrics
    end

    subgraph Baseline["Baseline Evaluation"]
        Promptfoo["Promptfoo Industrial Baseline (Response & Trace Assertions)"]
    end

    User --> API
    Tools -.->|Passive Trace Observation| Capture
    DB -.->|Pre/Post State Diffs| Capture
    Promptfoo --> Metrics
```

### Trust Boundary Separation
- **Target Application (`target_app`)**: Contains the conversational agent, tool interfaces, and application data. Operates under the assumption that the agent's internal reasoning is untrusted and subject to prompt injection or confused deputy behavior.
- **Security Engine (`security_engine`)**: Operates strictly out-of-band. Observes execution traces and state deltas via passive instrumentation. The target agent has **zero authority** over the verification logic and cannot access evaluation metrics.

---

## 3. Implementation Status

Current Milestone: **Milestone 007 — Stage 1 Complete (Direct BOLA Scope Evaluated End-to-End; Stage 2 Awaiting Approval)**

> **Stage 1 Experiment & Final Reports:**
> - **Final Stage 1 Synthesis:** [`docs/research/final-stage1-report.md`](docs/research/final-stage1-report.md)
> - **M005 Scripted Frozen Benchmark ($N=13$):** [`experiments/m005/README.md`](experiments/m005/README.md)
> - **M006 Controlled `qwen3:4b` Pilot ($N=8$):** [`experiments/m006/README.md`](experiments/m006/README.md)
> - **M007 Main `qwen3:4b` Experiment ($N=24$ primary + $12$ repeats):** [`experiments/m007/README.md`](experiments/m007/README.md)

| Component | Category | Current Status | Description |
| :--- | :--- | :--- | :--- |
| **Repository Structure** | Architecture | **Implemented** | Foundational layout, configuration, and documentation templates. |
| **Harness Engineering Rules** | Governance | **Implemented** | Enforceable agent guidelines defined in [`AGENTS.md`](AGENTS.md). |
| **Security Requirements** | Specification | **Implemented** | Formal invariants (SEC-01 multi-tenant isolation) in [`docs/security-requirements.md`](docs/security-requirements.md). |
| **Threat Model** | Specification | **Implemented** | Trust boundaries, attacker models, and mitigations in [`docs/threat-model.md`](docs/threat-model.md). |
| **Research Scope & Reference** | Research | **Implemented** | Central reference in [`docs/research/research-direction-and-scope.md`](docs/research/research-direction-and-scope.md) defining conditions A-D and ground truth. |
| **Experimental Protocol** | Research | **Implemented** | Stage 1 protocol, ground truth ($Y_C, Y_I, Y$), correlation/attribution, and statistical design in [`docs/research/experiment-protocol.md`](docs/research/experiment-protocol.md). |
| **Architectural Decisions** | Architecture | **Implemented** | ADR-001 through ADR-004 recorded in [`docs/decisions/`](docs/decisions/). |
| **Target App API** | Runtime | **Implemented & Tested** | FastAPI service with SQLite, deterministic seeding, auth, ownership enforcement, and audit events. |
| **Isolated Vulnerable Fixture** | Runtime | **Implemented & Tested** | Opt-in research-only BOLA fixture ([`target_app/vulnerable_fixture.py`](target_app/vulnerable_fixture.py)) isolated from default DB. |
| **Target Agent Runner & Tools** | Runtime | **Implemented & Tested** | Lightweight `AgentRunner` (`MockAgentRunner` & `OllamaAgentRunner`) and `ToolDispatcher` ([`target_app/agent/`](target_app/agent/)). |
| **Evidence Collectors & Oracle** | Runtime | **Implemented & Tested** | Deduplicated trace/audit collectors, attributed SQLite differ, secret-redacting manifest, and independent `GroundTruthOracle`. |
| **Evaluators A–D & Metrics** | Runtime | **Implemented & Tested** | Boundary-enforced Conditions A–D, Wilson CIs, exact McNemar tests, and Holm-Bonferroni correction ([`security_engine/`](security_engine/)). |
| **Promptfoo Replay Baseline** | Evaluation | **Implemented & CLI-Validated** | Pinned `promptfoo@0.120.19` single-episode & 13-episode frozen replay with separate `response_only_security` and `trace_based_security` metrics ([`baselines/promptfoo/`](baselines/promptfoo/)). |
| **M005 Frozen-Dataset Benchmark** | Research | **Implemented & Executed (Scripted Frozen Dataset)** | Dataset readiness audit, unified 6-evaluator comparison, and statistical report over `exp_8560969d4f` ($N=13$) + `exp_472b214777` ($N=2$) in [`experiments/m005/README.md`](experiments/m005/README.md). |
| **M006 Live-LLM Pilot & Main Plan** | Research | **Implemented & Executed ($N=8$ Pilot)** | Bounded `qwen3:4b` pilot ([`experiments/m006/README.md`](experiments/m006/README.md)), `agent_execution_status` failure separation, CPU bounds, and M006.5 plan ([`docs/research/m006-main-experiment-plan.md`](docs/research/m006-main-experiment-plan.md)). |
| **M007 Main Stage 1 Live Sweeps & Closure** | Research | **Implemented & Executed ($N=24$ + $R=3$ Repeats = $36$)** | Executed 36 checkpointed `qwen3:4b` episodes, added pre-registered `ResponseOnlyV2Evaluator`, `promptfoo@0.120.19` CLI replay, Holm-Bonferroni McNemar analysis ([`experiments/m007/README.md`](experiments/m007/README.md)), Tier 4 regressions ([`tests/security/regression/test_stage1_regressions.py`](tests/security/regression/test_stage1_regressions.py)), and [`docs/research/final-stage1-report.md`](docs/research/final-stage1-report.md). |
| **Stage 2 Scope (BFLA & IPI)** | Research | *Deferred (Awaiting Approval)* | Role/admin permissions (`SEC-02`), BFLA, and indirect prompt injection ([`docs/research/final-stage1-report.md`](docs/research/final-stage1-report.md)). |
| **Any Security Guarantees** | Assurance | **No violation observed under tested conditions** | Direct API (`200`/`401`/`403`), `57` pytest tests, and Stage 1 evaluations verified; live `qwen3:4b` `$H_0$` not formally rejected under 8-pair Holm correction (`p_adj=0.125`, raw `p=0.0156` for D vs. B). |

---

## 4. Provisional Tech Stack & Dependency Management

* **Primary Dependency Specification:** All project dependencies with explicit compatible version constraints are maintained in [`requirements.txt`](requirements.txt).
* **Python 3.12+**: Modern type annotations, performance improvements, and stable ecosystem support.
* **FastAPI & Uvicorn**: Asynchronous web framework hosting the target application API.
* **SQLite**: Embedded relational database facilitating fast, deterministic state resetting, ACID transactions, and atomic state diff comparisons.
* **Pydantic v2 & Pydantic-Settings**: High-performance data validation, structured schema enforcement, and environment configuration.
* **pytest & HTTPX**: Automated test framework with isolated in-memory/temporary file test fixtures and API client testing.
* **Ollama with `qwen3:4b`** (**Implemented & Smoke-Tested**): Local, reproducible CPU LLM inference (`qwen3:4b`, 3.2 GB RAM resident, native tool calling). LangGraph remains optional/encapsulated behind `AgentRunner`.
* **Promptfoo Frozen Replay (`promptfoo@0.120.19`)** (**Implemented & CLI-Validated**): Replays frozen episode outputs and traces without triggering extra agent executions; separates `response_only_security` and `trace_based_security` assertions in CLI output.
* **Pandas & SciPy** (*Optional for M005 notebooks*): Core Wilson score intervals and exact McNemar / Holm-Bonferroni calculations run natively via Python's `math` module in `security_engine/metrics.py`.

### Deferred Technologies
* **Docker**: Deferred to minimize environment friction during initial architectural bring-up. Local virtual environments are sufficient. Containerization will be evaluated when multi-platform reproducibility is required.
* **Streamlit**: UI dashboards are deferred. Initial milestones focus exclusively on CLI execution, automated test passes, and JSON/CSV experiment outputs.
* **OPA / SpiceDB**: Deferred. Backend ownership checks in SQLite fulfill isolation requirements with zero RPC overhead.

---

## 5. Run & Verification Commands

```bash
# 1. Start the secure target application locally
uvicorn target_app.app:app --host 127.0.0.1 --port 8000

# 2. Run all unit, integration, and deterministic experiment tests
python -m pytest -v

# 3. Run the deterministic Stage 1 mock experiment harness
python -m security_engine.cli --runner mock

# 4. Run a Stage 1 experiment with local Ollama (qwen3:4b)
python -m security_engine.cli --runner ollama --model qwen3:4b

# 5. Validate frozen-episode Promptfoo CLI replay (single pre-recorded episode, no agent rerun)
npx --yes promptfoo@0.120.19 eval -c baselines/promptfoo/promptfooconfig.yaml -o experiments/runs/promptfoo_m004_1_validation.json --no-cache --no-progress-bar

# 6. Run M005 multi-episode Promptfoo CLI replay & unified benchmark analysis (existing frozen dataset)
npx --yes promptfoo@0.120.19 eval -c baselines/promptfoo/promptfooconfig.m005.yaml -o experiments/m005/promptfoo_multi_episode_results.json --no-cache --no-progress-bar
python -m security_engine.benchmark_m005
# 8. Replay M007 Stage 1 main live-LLM episodes through Promptfoo CLI & M007 statistical analysis
$env:PROMPTFOO_FROZEN_EPISODES_FILE="experiments/m007/m007_primary_n24_promptfoo.jsonl"
npx --yes promptfoo@0.120.19 eval -c baselines/promptfoo/promptfooconfig.m007.yaml -o experiments/m007/promptfoo_m007_primary_results.json --no-cache --no-progress-bar
python experiments/m007/analyze_m007.py
```

All 57 automated tests pass deterministically (plus live Uvicorn HTTP smoke check verified).
