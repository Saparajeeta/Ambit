# Ambit — Buildathon Submission Notes

Thank you for reviewing **Ambit**.

Ambit is a trust and policy layer for agentic commerce: a deterministic gate that sits between an autonomous AI buying agent and payment execution, ensuring the agent can propose but never decide whether money moves.

## What to Look At First

1. **The 9-step demo**: `python demo_agent_lifecycle.py` (no keys, no network). Identity, attacks, buyer step-up, freeze, reconciliation, dispute evidence, circuit breaker, insights. The GIFs in the README show it and the dashboard.
2. **The gating boundary** (`checkout/service.py`, `gating/limits.py`): the LLM never touches an approve/block decision, and `/chat`, approvals and MCP all go through the same pipeline.
3. **Buyer-owned controls and receipts** (`principals/`, `attestation/`): the human's own limits and one-time-code approval, and a signed receipt that anyone can verify offline.
4. **`EVALUATION.md`**: every metric comes from a runnable script, including the cart-splitting bug we found in our own testing and then fixed.

## How to Run It

See the "Run it" section in [README.md](README.md). Fastest path:
```bash
python demo_agent_lifecycle.py
python -m pytest tests -q
```

## Honesty Notes

- Two evaluations (cart-building accuracy, LLM-as-judge) are explicitly marked pending re-verification in `EVALUATION.md` due to an environment-specific issue with sustained batch API calls — not hidden, not faked.
- Growth metrics are labeled directional/synthetic given the small sample size (n=8) — not presented as a production causal claim.
- Known production gaps (database, auth, agent identity, observability, PII handling) are listed explicitly in `README.md`'s Known Limitations, not discovered by a reviewer.

## Artifacts

- [`red_team_report.json`](red_team_report.json) — live adversarial testing, including the cart-splitting finding and fix.
- [`growth_metrics_report.json`](growth_metrics_report.json) — synthetic upsell experiment.
- [`eval_reports/`](eval_reports/) — RAG, gating robustness, trust validation, and agent accuracy reports.

We appreciate your time reviewing this submission.
