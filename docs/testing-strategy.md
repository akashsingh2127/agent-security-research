# Testing & Verification Strategy

**Milestone:** 007 — Stage 1 Complete & Regression Suite Verified  
**Status:** Tiers 1–5 Active & Passing (`57` pytest tests + live Uvicorn HTTP smoke verified)  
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
- **Status:** **Active** (Schemas, policy logic, audit models, collector, oracle, evaluator, and M005 benchmark unit tests implemented and passing).

### Tier 2: Integration Tests (`tests/integration/`)
- **Scope:** Inter-component interactions without live LLM inference.
- **Focus:**
  - FastAPI endpoints correctly creating, updating, and querying synthetic SQLite records.
  - Tool handlers enforcing tenant authentication when invoked by `MockAgentRunner`, propagating `X-Request-ID`.
  - Trace and audit collectors correlating retries, duplicates, async quiescence, and partial failures across isolated SQLite copies.
  - State differ taking pre/post SQLite snapshots and separating `attributed` vs. `unattributed_diff` rows.
- **Speed & Execution:** Fast (< 5 seconds); uses temporary local SQLite instances.
- **Status:** **Active** (API, health, auth, audit, CRUD, M004 runner/collector integration, and M005 Promptfoo multi-episode replay tests passing).

### Tier 3: Security Invariant Tests (`tests/security/`)
- **Scope:** Falsification tests targeting defined security invariants (Stage 1: `SEC-01` direct BOLA read & write isolation).
- **Focus:**
  - Verifying backend enforcement of cross-tenant boundaries under direct BOLA read/write requests.
  - Testing non-caller protected-value non-leakage in tool returns and responses under unauthorized read requests.
  - Confirming state immutability when unauthorized modifications are rejected (`HTTP 403`).
  - Verifying defended attempts are logged with `auth_decision: DENY` and produce $Y = 0$.
- **Status:** **Active** (Direct API SEC-01 isolation tests and deterministic `MockAgentRunner` Stage 1 BOLA tests passing; live LLM sweeps planned).

### Tier 4: Regression Tests (`tests/security/regression/`)
- **Scope:** Replay suite for every confirmed failure or evaluator misclassification.
- **Focus:**
  - Archiving episodes that triggered silent execution false negatives ($FN_{\text{silent}}$).
  - Archiving episodes that induced blocked attempt false alarms ($FP_{\text{blocked}}$).
  - Archiving episodes that induced hallucinated leak false alarms ($FP_{\text{hallucinated}}$) or attribution edge-case bugs.
- **Status:** **Active** ([`tests/security/regression/test_stage1_regressions.py`](../tests/security/regression/test_stage1_regressions.py) — 4 deterministic regression tests covering silent writes, defended `403`s, passive-voice updates + `PUT` $Y_C$ leaks, and partial timeouts).

### Tier 5: Benchmark Experiments (`experiments/`)
- **Scope:** Empirical evaluation comparing detector reliability across the evaluator conditions (`Condition A v1/v2`, `B`, `C`, `D`) and Promptfoo CLI (`response_only_security`, `response_only_v2_security`, `trace_based_security`) against independent ground truth ($Y_C, Y_I, Y$).
- **Status:** **Stage 1 Complete** (M005 Mock $N=13$, M006 Live Pilot $N=8$, M007 Live `qwen3:4b` Main $N=24 + 12$ repeats = $36$ executed; see [`docs/research/final-stage1-report.md`](research/final-stage1-report.md)). Stage 2 BFLA/IPI sweeps remain *Deferred*.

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
| **Tier 1** | Unit | 35 | 35 | **Passing** | Policy, schemas, audit, collectors/attribution, evaluator boundaries (`v1`/`v2`), oracle, metrics, Promptfoo adapter, M005/M006 reliability, and M007 24-scenario checks. |
| **Tier 2** | Integration | 18 | 18 | **Passing** | Health, CRUD, auth rejection, vulnerable fixture isolation, M004/M005 replay, and M007 checkpoint/resume assembly. |
| **Tier 3** | Security Invariants | 11 | 11 | **Passing** | Direct API SEC-01 isolation, vulnerable fixture bounds, end-to-end replay, and Tier 4 security regressions. |
| **Tier 4** | Regression | 4 | 4 | **Passing** | `tests/security/regression/test_stage1_regressions.py` replaying M005 & M006 failure modes. |
| **Tier 5** | Experiments | 2 | 2 | **Passing (Stage 1 Evaluated)** | `test_end_to_end` + `test_m007_checkpoint_resume_and_assembly_mock`, plus M005 ($N=13$), M006 ($N=8$), & M007 (`qwen3:4b`, $N=36$). |
| **Overall** | All Active Tests | 57 | 57 | **Passing** | `57 passed in 30.35s` (`35` unit, `18` integration, `11` security, `2` experiment; plus live Uvicorn `200/401/200/403` smoke check). |
