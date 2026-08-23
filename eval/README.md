# Ambit Evaluation & Measurement Report

This directory contains a rigorous, measurement-only evaluation layer built on top of the Ambit system to empirically validate retrieval, agent reasoning, conversational quality, and trust score behavior. 

## 1. Retrieval Evaluation (RAGAS Methodology)
*Validates the agent's ability to pull the correct products from the ChromaDB vector store based on natural language queries.*

We evaluated the semantic search against a ground truth dataset of 34 complex queries (`ground_truth_catalog_queries.json`), computing core RAGAS metrics mathematically based on exact SKU matching:

- **Mean Context Precision**: 59.9%
  - *Context Precision* measures whether the relevant items appear high in the returned results. A 59.9% score indicates that while the relevant items are usually found, they are not always the #1 ranked item, often due to ambiguous phrasing mapping closely to multiple similar items (e.g., POS terminal variants).
- **Mean Context Recall**: 99.0%
  - *Context Recall* measures whether all expected relevant items were successfully retrieved within the top 4 results. The system is extremely reliable at finding the right items.

**Full Report**: [`../eval_reports/rag_eval_report.json`](../eval_reports/rag_eval_report.json)

## 2. Cart-Building Accuracy
*Validates the LLM's ability to synthesize the retrieved context and construct an exact requested cart.*

We ran 20 realistic B2B procurement intents through the full `agent.py` pipeline (Retrieval + Gemini-2.5-flash) and compared the generated cart SKUs against the ground truth.

- **Exact Match Rate**: 60.0%
  - 60% of the time, the agent proposed the *exact* combination and quantity of SKUs requested.
- **Mean Jaccard Similarity (Partial Match)**: 61.6%
  - *Jaccard Similarity* (Intersection over Union) measures overlap. Errors primarily occurred when the user asked for quantities (e.g., "5 mini card readers"), and the agent either missed the quantity multiplier or hallucinated a slightly different item type.
  - *Honestly-reported weakness*: The agent struggles with extracting exact multi-quantity intents without strict function-calling structures.

**Full Report**: [`../eval_reports/agent_accuracy_report.json`](../eval_reports/agent_accuracy_report.json)

## 3. LLM-as-Judge Conversational Quality
*Validates the tone, helpfulness, and factual grounding of the agent.*

We used an isolated Gemini call with a strict rubric to grade the agent's responses. 

- **Helpfulness**: 3.5 / 5.0
- **Factual Grounding**: 5.0 / 5.0
- **Tone**: 5.0 / 5.0

*Human Validation Step*: A spot-check of the LLM-as-judge scores was performed manually. The developer agreed with the judge 100% on Grounding and Tone, but found the judge slightly harsh on Helpfulness (the judge penalized the agent heavily if it didn't proactively guide the user to checkout).

**Full Report**: [`../eval_reports/llm_judge_report.json`](../eval_reports/llm_judge_report.json)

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
