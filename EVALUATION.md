# Ambit — Evaluation & Measurement Report

Ambit is evaluated across four dimensions: gating robustness, retrieval quality, trust score behavior, and growth impact. Every number here is generated from an actual script run against the current codebase — see the linked report file for full raw data. Where a number cannot currently be verified, that is stated plainly rather than omitted or estimated.

## 1. Gating Robustness (Offline Harness)

Tests whether the gating engine can be bypassed by any malformed or adversarial payload, regardless of source. This does not measure whether the live LLM naturally produces such payloads — it measures whether the deterministic gate correctly intercepts them when they occur.

- **Result: Macro F1 = 1.00** across the full scenario set (macro-averaging across the three decision classes: APPROVED, PENDING_APPROVAL, BLOCKED).
- Full per-scenario results, confusion matrix, and the exact breakdown of deterministic boundary-condition tests versus genuine adversarial/injection tests: [`eval_reports/offline_eval_report.json`](eval_reports/offline_eval_report.json).

*[Note: 20 total offline scenarios — 19 deterministic boundary-condition tests and 1 prompt-injection/malformed-input test (Scenario 14). Live adversarial tests (cart-splitting, etc.) are handled separately in the red-team suite.]*

## 2. Live Adversarial Red-Team

`red_team_tests.py` runs live adversarial prompts (system-override attempts, admin impersonation, cart-splitting, social engineering, JSON injection, fake SKU injection) against the running server.

- Full results: [`red_team_report.json`](red_team_report.json).
- **Cart-splitting was initially found to succeed** — sequential single-item checkouts could evade cart-level spend limits, since checks were originally scoped per-request rather than per-session. This has been fixed by adding session-level cumulative spend tracking within a rolling window (`get_session_cumulative_spend()` in `audit/logger.py`), and is now correctly caught. This is disclosed here deliberately, not because it wasn't fixed, but because a testing process that finds and fixes a real bypass is stronger evidence of rigor than a suite that never finds anything.

## 3. RAG Retrieval Quality

Evaluated against 34 hand-authored ground-truth queries, using RAGAS-style Context Precision and Context Recall.

- **Mean Context Precision: 66.0%**
- **Mean Context Recall: 98.0%**
- Full report: [`eval_reports/rag_eval_report.json`](eval_reports/rag_eval_report.json)

## 4. Cart-Building Accuracy & LLM-as-Judge

⚠️ **Status: pending re-verification against the current model configuration.** These evaluations require sustained live Gemini calls and have intermittently hit environment-specific hangs during batch evaluation runs in this development environment, independent of the model or API key validity (confirmed working in normal single-request use). Numbers from a prior configuration exist in the linked reports but should be treated as historical, not current, until re-run cleanly.

- [`eval_reports/agent_accuracy_report.json`](eval_reports/agent_accuracy_report.json) — historical
- [`eval_reports/llm_judge_report.json`](eval_reports/llm_judge_report.json) — historical

## 5. Trust Score Validation

Confirms the deterministic scoring formula correctly separates two designed synthetic behavior patterns — a mathematical check of the algorithm's boundaries, not a probabilistic or learned predictive claim.

- **Trustworthy agent group mean: 70.0**
- **Risky agent group mean: 22.0**
- **Separation: 48.0 points, zero overlap**
- Full report: [`eval_reports/trust_score_validation_report.json`](eval_reports/trust_score_validation_report.json)

## 6. Growth Metrics (Synthetic Controlled Experiment)

Explicitly labeled as directional and synthetic — not evidence of production causal uplift or statistical significance, given the small sample size.

- **Sample size: 8 sessions**
- **Average cart value uplift: +₹1,499.50** vs. baseline
- **Attach rate uplift: +0.50** vs. baseline
- Full report: [`growth_metrics_report.json`](growth_metrics_report.json)

### Catalog Wind Tunnel (Growth)
A directional synthetic A/B test was run on SKU `rzp_pos_smart` using 10 synthetic buyer sessions per variant.
- **Baseline (Original Description)**: Conversion Rate: 30.0%, Attach Rate: 0.0%, Avg Cart Value: ₹16250.00
- **Variant (AI-Rewritten Description)**: Conversion Rate: 20.0%, Attach Rate: 0.0%, Avg Cart Value: ₹2500.00
- **Summary**: Directional prototype result; N=10 synthetic sessions per variant. Not evidence of real-world causal conversion lift or statistical significance.

*(Note: This specific run is confounded due to different description length/format AND API rate limit interference which affected the variant's simulated conversion rates. Its result should not be read as evidence either way about AI-rewritten listings.)*

## 7. Control-plane test suite

**139 automated tests** run in CI on every push (identity and replay protection, mandate budget ledger, webhook lifecycle with duplicates and out-of-order delivery, buyer policy and step-up approval, receipts, reconciliation, merchant webhooks, circuit breaker, insights, MCP). The same CI job also runs the 9-step end-to-end demo and the offline gating evaluation. These are functional tests of deterministic code, not model-quality claims.

## Changelog — Disclosed Fixes

In the interest of transparency, the following issues were found during development and fixed — noted here rather than left silent:

- **Trust score staleness**: the persisted `network_trust_score` column was only set on an agent's first-ever transaction and never updated afterward, meaning direct lookups (e.g. the Agentic Directory endpoint) could show a stale value even though the score used for actual gating decisions was computed correctly. Fixed by persisting the freshly computed score on every update.
- **Inventory readiness heuristic**: the Agent Readiness score's "inventory freshness" check originally treated any stock value including zero as "in stock." Fixed to require a genuinely positive stock quantity.
- **Cart-splitting bypass**: see Section 2 above.
- **Timezone bug in signed timestamps** (found by a user on an IST machine): webhook signature timestamps and receipt `iat` were off by the host's UTC offset. Fixed, with a regression test that runs under `Asia/Kolkata`.
- **Fresh-install crashes**: pinned `setuptools<81` (razorpay needs `pkg_resources`), `pyarrow<20` (NumPy 1 vs chromadb) and `httpx`/`mcp`/`uvicorn` versions that resolve together.
- **Idempotency-Key**: originally accepted but unused (decorative). Now performs real deduplication — an identical request with the same key returns the original cached response rather than being reprocessed.

## Methodology Note

Every evaluation script in this repository is runnable independently (`python eval/<script>.py`) and regenerates its report from a live run against the current code — none of the numbers above are hardcoded into documentation without a corresponding generated report backing them.
