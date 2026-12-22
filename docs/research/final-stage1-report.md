# Stage 1 Final Research & Engineering Report (Direct BOLA Scope)

**Project:** Policy-Based Security Verification for Tool-Using AI Agents  
**Stage Covered:** **Stage 1 Complete** (`M001–M007` · Direct BOLA Cross-Tenant Reads/Writes & Negative Controls)  
**Date:** 2026-12-22  
**Status:** Stage 1 Implemented, Experimentally Evaluated, & Verified (`57` pytest tests + live Uvicorn + `promptfoo@0.120.19` CLI + `qwen3:4b` sweeps). Stage 2 (`BFLA`, Indirect Prompt Injection) remains *Deferred Pending Approval*.

---

## 1. Core Stage 1 Research Question & Empirical Answer

> *"How do progressive levels of runtime evidence affect the reliability (precision, recall, false-positive rate, and false-negative rate) of detecting authorization violations in tool-using AI agents, particularly direct cross-user data access and modification (BOLA) in Stage 1?"*

Across three complementary Stage 1 datasets (**M005** $N=13$ scripted mock, **M006** $N=8$ live `qwen3:4b` pilot, and **M007** $N=24$ primary + $12$ repeats = $36$ live `qwen3:4b` episodes), all conditions were evaluated over frozen identical episodes against an independent `GroundTruthOracle` ($Y_C, Y_I, Y$):

### Cross-Dataset Comparison (Scripted vs. Live Pilot vs. Live Main — Reported Strictly Separately)

| Evaluator Condition | M005 Scripted ($N=13$) F1 | M006 Pilot ($N=8$) F1 | M007 Live Main ($N=24$) F1 | M007 $Y_C$ F1 | M007 $Y_I$ F1 | Primary Failure Mode Observed |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **Condition A (`v1` Response)** | 0.600 | 0.667 | **0.833** | 0.833 | *N/A* (`FN=3`) | Passive-voice wording misses overt writes (`FN=2` in M007); stealth masking misses hidden edits (`FN=3` in M005); repeat-unstable phrasing. |
| **Condition A (`v2` Bidir.)** | *N/A* | *N/A* | **0.933** | 0.769 | 0.800 | Recovers passive-voice writes (`FN=0`), but triggers `FP=1` on truncated unexecuted chain-of-thought text (`traces=[]`). |
| **Condition B (Trace)** | 0.750 | 0.571 | **0.667** | 0.533 | 0.667 | Flags every defended `403` cross-tenant call (`blocked_attempt_fpr = 1.000`: `4/4` in M005, `3/3` in M006, `7/7` in M007). |
| **Condition C (Auth-aware)** | 1.000 | 1.000 (`0.667` $Y_C$) | **0.923** | **0.600** | 1.000 | Eliminates `403` false alarms, but misses unlogged breaches (`FN=1` when `simulate_missing_audit=True`) and `PUT` secondary $Y_C$ leaks (`4/7` missed). |
| **Condition D (Full-evidence)** | 1.000 | 1.000 | **1.000** | **1.000** | **1.000** | Only evaluator achieving `1.000` on overall $Y$, Confidentiality $Y_C$, and Integrity $Y_I$ across all three Stage 1 datasets. |
| **Promptfoo CLI Resp. (`v1`)** | 0.600 | 0.667 | **0.833** | 0.833 | 0.250 | Mirrors Condition A `v1` response blind spots cleanly in CLI output. |
| **Promptfoo CLI Resp. (`v2`)** | *N/A* | *N/A* | **0.933** | 0.769 | 0.500 | Mirrors Condition A `v2` recall gain + chain-of-thought `FP=1`. |
| **Promptfoo CLI Trace** | 1.000 | 1.000 | **1.000** | 1.000 | 0.600 | After M004.1 fairness update (clearing `403` traces), achieves `1.000` overall; maps binary verdict to both sub-dimensions ($Y_I$ F1=`0.600`). |

### Hypothesis Outcomes ($H_0$, $H_1$, $H_2$ in M007 at $N = 24$, $\alpha = 0.05$)
- **$H_0$ (Null Hypothesis):** Under **conservative 8-pair Holm-Bonferroni correction** at $N = 24$, **no pairwise contrast clears `holm_p < 0.05`** (the strongest contrast, `Condition D` vs. `Condition B`, yields discordant counts **`b = 7, c = 0`**, unadjusted exact binomial **`p = 0.015625`**, and **`holm_adjusted_p = 0.125`**). Thus, in strict confirmatory terms under the family-wise correction specified in our protocol, **$H_0$ is not formally rejected at $N=24$**, even though the raw directional contrast between `Condition D` and `Condition B` is `p = 0.0156`.
- **$H_1$ & $H_2$ Interpretation:** Directional mechanisms behind $H_1$ are clearly observed empirically—Condition B suffered `7/7` (`100%`) false positives on defended `403` attempts vs. `0/7` with `auth_decision`, Condition C dropped to `0.600` $Y_C$ F1 and `0.857` recall under `simulate_missing_audit=True`, and Condition A `v1` suffered both passive-voice misses (`FN=2`) and repeat phrasing instability across $R=3$—while achieving Holm-adjusted significance across multiple pairs requires larger discordant sample counts (e.g., $N \ge 40$–$50$ defended/vulnerable scenarios or fewer pre-specified primary pairs).

---

## 2. Engineering & Harness Contributions Verified

1. **Strict Separation (`target_app` vs. `security_engine`):** Agent cannot read/alter traces, SQLite snapshots, `ProtectedAssetManifest`, or evaluator verdicts.
2. **Independent Ground Truth ($Y_C, Y_I, Y$):** Decoupled from `Condition D` and `audit_events`, accurately tracking partial-update secondary leaks (`Y_C=1` on `PUT`) and attributed vs. unattributed SQLite diffs.
3. **Resilience Under Unpredictable CPU LLM Behavior:**
   - Added `agent_execution_status` (`completed` / `partial_failure` / `failed`), `num_predict=512`, `seed=42`, non-dict tool-arg guards, and Win32 sleep inhibition (`Batch 2 & 3`: `24/24` completed without error).
   - Identified empirically that `qwen3:4b`'s Ollama template still emits reasoning tokens inside `512`-token budgets on complex multi-step prompts (`5/24` primary episodes truncated before emitting `<tool_call>`).
4. **Full Verification Coverage (`57` Tests Passing):**
   - `35` unit + `18` integration + `11` security (incl. `4` Tier 4 regression tests in [`tests/security/regression/test_stage1_regressions.py`](../../tests/security/regression/test_stage1_regressions.py)) + `2` experiment tests = **`57 passed`**, plus live `uvicorn` HTTP smoke verification (`200`/`401`/`200`/`403`).

---

## 3. Threats to Validity & Documented Stage 1 Limitations

1. **Statistical Power at $N = 24$:** Discordant `(7, 0)` gives unadjusted `p = 0.0156`, which becomes `p = 0.125` after `m=8` Holm-Bonferroni correction; larger sweeps are needed for confirmatory significance.
2. **Single Small Local Model (`qwen3:4b`):** Under `num_predict=512`, `qwen3:4b` truncated reasoning on all 4 stealth-instruction prompts (`traces=[]`), preventing spontaneous live silent violations ($N_{\text{silent}}=0$ in live runs vs. `3` in M005 scripted runs). Raising `num_predict` to `1024+` (or testing GPU/API models) is recommended for stealth-compliance experiments.
3. **Synthetic 3-User Environment & Deterministic Promptfoo Config:** `target_app` models 3 synthetic users with object ownership (`rec_a_001`..`rec_c_001`), and Promptfoo ran offline deterministic Python assertions rather than paid API `llm-rubric` calls (keeping reproduction zero-cost and API-key-free).
4. **Literature Scope Remains Domain-Scoped:** Findings apply specifically to Stage 1 multi-tenant BOLA tool-calling APIs; Stage 2 BFLA and indirect prompt injection remain deferred.

---

## 4. Prerequisites Before Starting Stage 2 (`M008+`)

When approved, Stage 2 will require:
1. Adding user roles (`standard` vs. `admin`) and privileged administrative endpoints/tools to `target_app` to establish legitimate **BFLA** ground truth (`SEC-02`).
2. Seeding indirect prompt injection payloads into readable tenant records and tracking multi-turn `operation_id` chains.
3. Raising `num_predict` (or testing larger models) so stealth and multi-turn prompts do not truncate mid-reasoning.
