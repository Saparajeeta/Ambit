# Ambit: Buildthon Submission Notes

Thank you for reviewing **Ambit**. 

This system represents a production-grade, hardened reference implementation demonstrating a Bounded AI Checkout flow. The goal is to provide a complete, secure template that aligns with the Unified Agent Protocol (UAP) vision—where AI agents can safely propose purchases, but a deterministic, immutable gating layer handles the approval, risk caps, and actual payment via Razorpay.

## Key Highlights for Reviewers

1. **Security & Gating**: The AI agent **never** accesses live Razorpay credentials or modifies the merchant configuration. The entire security boundary is explicitly enforced in Python (`gating/limits.py`). Prompt injection attempts are flagged and logged, but the real safety guarantee comes from downstream deterministic validation and gating that never trusts LLM output regardless of whether injection succeeded.
2. **Immutable Audit Trail**: All decisions are recorded to an append-only ledger (`audit_logs_v2.db`). We employ `sqlite3` WAL mode and read-modify-write locks (`BEGIN IMMEDIATE`) to prevent concurrency bugs when dealing with agent trust scores.
3. **Cross-Merchant Trust Ledger**: The agent maintains a portable "Agent Passport". Try the deterministic replay demo to see how an agent builds a clean reputation at Merchant A, dynamically raising its spend cap at Merchant B.
4. **Data Privacy (DPDP)**: Supports crypto-shredding to safely purge customer PII without breaking financial audit integrity.
5. **Deterministic Replay Mode**: For reliable judging without hitting live Gemini rate limits, use the replay runner: `python demo_replay_mode.py`.

## Artifacts included
- `growth_metrics_report.json` - Demonstrates the quantifiable upsell value of the AI agent.
- `red_team_report.json` - Demonstrates the AI's resilience to prompt injection and malicious item additions.

We appreciate your time evaluating our submission!
