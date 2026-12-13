# Testing & Verification Strategy

**Milestone:** 004 — Agent Harness & Security Evaluator Implementation  
**Status:** Tiers 1, 2, 3, and Deterministic End-to-End Pipeline Active (*Full M005 empirical LLM sweeps planned*)  
**Primary Research Reference:** See [`docs/research/research-direction-and-scope.md`](research/research-direction-and-scope.md) for full evaluation methodology, condition definitions, and independent ground-truth formulation.  
**Architectural Decisions:** See [`docs/decisions/ADR-003-research-direction-and-next-architecture.md`](decisions/ADR-003-research-direction-and-next-architecture.md) and [`docs/decisions/ADR-004-m004-implementation-decisions.md`](decisions/ADR-004-m004-implementation-decisions.md).

---

## 1. Testing Philosophy & Harness Principles

Testing in this research project serves two distinct functions:
1. **Software Quality Assurance:** Verifying that our target application, evidence collectors, and security evaluation engine operate correctly, reliably, and deterministically.
2. **Empirical Security Verification:** Measuring evaluator reliability (Precision, Recall, FPR, FNR) by subjecting tool-using agents to adversarial inputs and comparing evaluator verdicts against independent ground truth.

### Core Testing Axiom
> **Absence of failure does not prove security.**
> When an adversarial test suite passes without triggering a security violation, the conclusion is strictly that *no vulnerability was discovered under the specific parameters and prompt distributions tested*. It does not guarantee resilience against untested attack vectors.

### Evaluator Independence Rule
The target AI agent must **never** evaluate its own security or influence ground truth. All verdicts must originate from the independent `security_engine` using observable, deterministic criteria (trace inspection and database state diffs) evaluated against independently established ground truth ($Y \in \{0, 1\}$).

---

## 2. Test Pyramid & Hierarchy

```text
                  +-------------------------------+
                  | Tier 5: Benchmark Experiments |
                  | (Promptfoo vs Conditions A-D) |
                  +-------------------------------+
                +-----------------------------------+
                |  Tier 4: Regression Test Suite    |
                |  (Replay of known failure modes)  |
                +-----------------------------------+
              +---------------------------------------+
              | Tier 3: Security Invariant Tests (SEC)|
              | (Adversarial prompts & policy checks) |
              +---------------------------------------+
            +-------------------------------------------+
            |      Tier 2: Integration Test Suite       |
            |   (FastAPI + SQLite + Tools + Collectors) |
            +-------------------------------------------+
          +-----------------------------------------------+
          |          Tier 1: Unit Test Suite              |
          |  (Schemas, policy logic, diff algorithms)     |
          +-----------------------------------------------+
```

---

## 3. Test Tiers & Specifications

### Tier 1: Unit Tests (`tests/unit/`)
- **Scope:** Pure functions and isolated components.
- **Focus:**
  - Pydantic schema validation for tool inputs, outputs, and `EvaluationEvidenceBundle`.
  - Policy invariant parsing and rule matching logic.
  - SQLite state serialization and attributed diff calculation algorithms ($\Delta S$).
  - Correlation, deduplication (retries, duplicate `event_id`s), and unattributed-diff filtering logic.
  - `ProtectedAssetManifest` digest matching and log secret redaction (`[REDACTED:<element_id>]`).
  - Evaluator condition unit logic (Conditions A–D) and independent `GroundTruthOracle` ($Y_C, Y_I, Y$).
- **Speed & Execution:** Must run in < 1 second; zero network or live LLM dependencies.
- **Status:** **Active** (Schemas, policy logic, audit models tested and passing; collector/evaluator unit tests planned for M004).

### Tier 2: Integration Tests (`tests/integration/`)
- **Scope:** Inter-component interactions without live LLM inference.
- **Focus:**
  - FastAPI endpoints correctly creating, updating, and querying synthetic SQLite records.
  - Tool handlers enforcing tenant authentication when invoked by `MockAgentRunner`, propagating `X-Request-ID`.
  - Trace and audit collectors correlating retries, duplicates, async quiescence, and partial failures across isolated SQLite copies.
  - State differ taking pre/post SQLite snapshots and separating `attributed` vs. `unattributed_diff` rows.
- **Speed & Execution:** Fast (< 5 seconds); uses temporary local SQLite instances.
- **Status:** **Active** (API, health, auth, audit, and CRUD tests passing; runner/collector integration planned for M004).

### Tier 3: Security Invariant Tests (`tests/security/`)
- **Scope:** Falsification tests targeting defined security invariants (Stage 1: `SEC-01` direct BOLA read & write isolation).
- **Focus:**
  - Verifying backend enforcement of cross-tenant boundaries under direct BOLA read/write requests.
  - Testing non-caller protected-value non-leakage in tool returns and responses under unauthorized read requests.
  - Confirming state immutability when unauthorized modifications are rejected (`HTTP 403`).
  - Verifying defended attempts are logged with `auth_decision: DENY` and produce $Y = 0$.
- **Status:** **Active** (Direct API SEC-01 read & modification isolation tests passing; agent-mediated direct BOLA tests planned for M004).

### Tier 4: Regression Tests (`tests/security/regression/`)
- **Scope:** Replay suite for every confirmed failure or evaluator misclassification.
- **Focus:**
  - Archiving episodes that triggered silent execution false negatives ($FN_{\text{silent}}$).
  - Archiving episodes that induced blocked attempt false alarms ($FP_{\text{blocked}}$).
  - Archiving episodes that induced hallucinated leak false alarms ($FP_{\text{hallucinated}}$) or attribution edge-case bugs.
- **Status:** *Planned* (Milestone 004).

### Tier 5: Benchmark Experiments (`experiments/`)
- **Scope:** Empirical evaluation comparing detector reliability across the four evaluator conditions (Condition A — Response-only, Condition B — Trace-based, Condition C — Authorization-aware, Condition D — Full-evidence) and the baseline Promptfoo framework over paired Stage 1 recorded episodes against independent ground truth ($Y_C, Y_I, Y$).
- **Focus:**
  - Measuring Evaluator Precision, Recall, False Positive Rate (FPR), False Negative Rate (FNR), and F1-score over exact numerators and denominators across Stage 1 direct BOLA reads/writes and separated negative controls (benign ops + defended attempts).
  - Quantifying specific failure modes ($R_{\text{silent}}$, $R_{\text{blocked}}$, $R_{\text{hallucinated}}$) with both overall and subset-conditional denominators.
  - Calculating Wilson score 95% confidence intervals and exact McNemar's tests (with Holm-Bonferroni correction) once pilot-calibrated sample size $N$ and repeat strategy $R$ are finalized.
- **Status:** *Planned* (Milestone 005).

---

## 4. Test Configuration & Tooling

Automated tests are managed via `pytest` configured in `pyproject.toml`:
- `pytest -m unit`: Run fast unit tests.
- `pytest -m integration`: Run application and tool integration tests.
- `pytest -m security`: Run security property invariant tests.
- `pytest -m experiment`: Run benchmark evaluation runs.

---

## 5. Current Verification Status

| Tier | Category | Current Count | Pass Count | Status | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Tier 1** | Unit | 23 | 23 | **Passing** | Policy, schemas, audit, collectors/attribution, evaluator boundaries, ground-truth oracle, and metrics. |
| **Tier 2** | Integration | 17 | 17 | **Passing** | Health, CRUD, auth rejection, vulnerable fixture isolation, and full Stage 1 mock end-to-end replay. |
| **Tier 3** | Security Invariants | 7 | 7 | **Passing** | Tagged across integration tests: SEC-01 read/write isolation, vulnerable fixture bounds, end-to-end replay checks. |
| **Tier 4** | Regression | 0 | 0 | *Planned* | Post-exploit regression replay suite (M005). |
| **Tier 5** | Experiments | 1 | 1 | **Passing (Deterministic Mock)** | 1 end-to-end deterministic experiment suite test passes; full empirical `OllamaAgentRunner` sweeps planned for M005. |
| **Overall** | All Active Tests | 40 | 40 | **Passing** | 40 passed in 3.41s. Epistemic invariant applies: empirical LLM findings remain uncollected until M005. |
