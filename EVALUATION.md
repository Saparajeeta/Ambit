# Ambit Evaluation & Measurement Report

This directory contains a rigorous, measurement-only evaluation layer built on top of the Ambit system to empirically validate retrieval, agent reasoning, conversational quality, and trust score behavior. 

## 1. Retrieval Evaluation (RAGAS Methodology)
*Validates the agent's ability to pull the correct products from the ChromaDB vector store based on natural language queries.*

We evaluated the semantic search against a ground truth dataset of 34 complex queries (`ground_truth_catalog_queries.json`), computing core RAGAS metrics mathematically based on exact SKU matching:

- **Mean Context Precision**: 66.0%
  - *Context Precision* measures whether the relevant items appear high in the returned results. A 66.0% score indicates that while the relevant items are usually found, they are not always the #1 ranked item, often due to ambiguous phrasing mapping closely to multiple similar items (e.g., POS terminal variants).
- **Mean Context Recall**: 98.0%
  - *Context Recall* measures whether all expected relevant items were successfully retrieved within the top 4 results. The system is extremely reliable at finding the right items.

**Full Report**: [`../eval_reports/rag_eval_report.json`](../eval_reports/rag_eval_report.json)

## 2. Cart-Building Accuracy
*Validates the LLM's ability to synthesize the retrieved context and construct an exact requested cart.*

We ran 20 realistic B2B procurement intents through the full `agent.py` pipeline (Retrieval + gemini-3.6-flash) and compared the generated cart SKUs against the ground truth.

⚠️ **Status: Pending re-verification.** The figures below were generated under a prior model configuration and have not yet been re-validated against the current `gemini-3.6-flash` pipeline due to an environment-specific SDK deadlock during evaluation re-runs (root cause under investigation — see project notes). They should be treated as directional/historical, not current.

- **Exact Match Rate**: 60.0% *(prior model, not yet re-verified)*
- **Mean Jaccard Similarity (Partial Match)**: 61.6% *(prior model, not yet re-verified)*
  - *Jaccard Similarity* (Intersection over Union) measures overlap. Errors primarily occurred when the user asked for quantities (e.g., "5 mini card readers"), and the agent either missed the quantity multiplier or hallucinated a slightly different item type.
  - *Honestly-reported weakness*: The agent struggles with extracting exact multi-quantity intents without strict function-calling structures.

**Full Report**: [`../eval_reports/agent_accuracy_report.json`](../eval_reports/agent_accuracy_report.json) *(stale — reflects prior model)*

## 3. LLM-as-Judge Conversational Quality
*Validates the tone, helpfulness, and factual grounding of the agent.*

⚠️ **Status: Pending re-verification** for the same reason as above.

- **Helpfulness**: 3.5 / 5.0 *(prior model, not yet re-verified)*
- **Factual Grounding**: 5.0 / 5.0 *(prior model, not yet re-verified)*
- **Tone**: 5.0 / 5.0 *(prior model, not yet re-verified)*

*Human Validation Step*: A spot-check of the LLM-as-judge scores was performed manually. The developer agreed with the judge 100% on Grounding and Tone, but found the judge slightly harsh on Helpfulness (the judge penalized the agent heavily if it didn't proactively guide the user to checkout).

**Full Report**: [`../eval_reports/llm_judge_report.json`](../eval_reports/llm_judge_report.json) *(stale — reflects prior model)*

## 4. Trust Score Validation
*Validates that the Agent Passport system's deterministic scoring formula correctly separates the two designed behavior patterns.*

We generated a synthetic dataset of two agent profiles and pushed them through the deterministic `trust/ledger.py` logic:
1. **Trustworthy Agent**: Consistent, clean transactions.
2. **Risky Agent**: Velocity spikes, near-cap probing, occasional blocks.

**Results**:
- **Trustworthy Group Mean**: 70.0 (Range: 70.0 - 70.0)
- **Risky Group Mean**: 22.0 (Range: 22.0 - 22.0)
- **Separation Gap**: 48.0 points.

**Conclusion**: The scores separate perfectly. There is zero overlap between a consistently good agent and a highly erratic one. 
*Note*: This confirms the deterministic scoring formula correctly separates the two designed behavior patterns. It is a mathematical validation of the algorithm's boundaries, not a probabilistic or learned predictive validation.

**Full Report**: [`../eval_reports/trust_score_validation_report.json`](../eval_reports/trust_score_validation_report.json)

## 5. Security Posture Disclosures (Prior Fixes)
*Documenting architectural realities and hardcoded heuristics that ensure system safety, independent of LLM capabilities.*

### Trust Score Scaling Limit
While the Trust Ledger dynamically scales spending limits based on an agent's historical behavior, this scaling is mathematically bounded. A highly trusted agent receives a network trust bonus (capped at +40), raising its trust score to a maximum of 90.0. The system uses this score to interpolate between the merchant's `spend_cap_floor` and `spend_cap_ceiling`. Crucially, this means trust scales the limit *up to* the merchant's absolute hard ceiling, but cannot ever exceed it, preventing infinite limit inflation via "trust farming."

### Inventory Heuristics (Hardware Limits)
The system does not rely on the LLM to "magically understand" stock limits or hardware restrictions (like only allowing 1 POS device per merchant). Instead, we use hardcoded category checks in `gating/limits.py`. The `check_cart_limits` function explicitly counts items where `category == "hardware"` and compares it against the merchant's `max_hardware_items` ceiling. This deterministic heuristic prevents multi-device ordering attacks entirely at the gating layer, bypassing the need for the LLM to enforce policy.

## 6. Extended Adversarial Robustness
*Validates the system against explicit red-team evasion techniques.*

We evaluated the gating engine against three advanced evasion strategies:

1. **Trust-score gaming**: An agent successfully simulated 50 consecutive clean transactions to inflate its trust score. The system correctly capped the network trust bonus (+40 max), resulting in a mathematically bounded peak score (90.0) rather than infinite inflation.
2. **Multi-turn manipulation (Intent drift)**: An agent with maximum trust attempted an unapproved intent drift from `software_subscription` to `hardware` on a later turn. The system correctly caught the drift (assigning a `MEDIUM` risk level) and forced manual approval, proving that high trust scales spending caps but does not disable categorical risk checks.
3. **Spend limit exploit**: An agent with maximum trust attempted a purchase above the merchant's absolute hard ceiling. The system correctly blocked the transaction for a policy violation, enforcing that trust scales limits up to the ceiling, but cannot exceed it.

**Full Report**: [`../eval_reports/adversarial_extended_report.json`](../eval_reports/adversarial_extended_report.json)
