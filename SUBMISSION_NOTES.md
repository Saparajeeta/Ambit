# Ambit — Buildathon Submission Notes

Thank you for reviewing **Ambit**.

Ambit is a trust and policy layer for agentic commerce: a deterministic gate that sits between an autonomous AI buying agent and payment execution, ensuring the agent can propose but never decide whether money moves.

## What to Look At First

1. **The gating boundary** (`gating/limits.py`, `main.py`) — the core claim of this project is that the LLM never touches an approve/block decision. This is verifiable directly in the code, not just asserted in this document.
2. **The Agent Passport** (`trust/ledger.py`, Trust view in the dashboard) — a portable, two-layer trust score that dynamically scales an agent's spending authority. This is the project's primary differentiator relative to Razorpay's existing live pilots.
3. **`EVALUATION.md`** — every metric in this submission is generated from a runnable script, including one item (cart-splitting) that was found broken during our own testing and then fixed, disclosed here rather than hidden.

## How to Run It

See the Quickstart section in [README.md](README.md). The fastest way to see the full system without any API keys is:
```bash
python demo_replay_mode.py
```
For the autonomous agent-to-agent flow:
```bash
python demo_ai_buyer.py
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
