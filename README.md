# Ambit — Trust Infrastructure for Agentic Commerce

**When an AI agent spends money on someone's behalf, how much should it be trusted — today, versus after a hundred clean transactions?**

Ambit is a deterministic policy and trust layer that sits between autonomous AI buying agents and payment execution. The agent proposes; code disposes. Every transaction is validated against a live catalog, checked against the buyer's original intent, scored against a portable trust ledger, and routed to auto-approval, human sign-off, or a hard block — all explainable, all auditable, none of it decided by the LLM.

Built for the **Razorpay AI Buildathon 2026**, Track: *AI Growth & Agentic Commerce*.

---

## The Problem

AI agents are becoming buyers, not just assistants. Razorpay's own live pilots (Zomato, Swiggy, bigbasket, Vi) already let agents complete purchases inside a chat, backed by UPI Reserve Pay's pre-authorized payment execution. That solves *whether a payment can happen at all*. It does not solve a layer above it: **whether this specific agent's specific proposed purchase should be allowed to reach that point** — given the merchant's own rules, the buyer's original intent, and what this agent has actually done before.

Globally, this exact gap is an active race: Visa (Trusted Agent Protocol, Agent Score), Mastercard (Agent Pay, Verifiable Intent), Google (AP2's cryptographic mandates), OpenAI/Stripe (ACP's scoped tokens), and Experian (Agent Trust / KYA) are all building pieces of it. NPCI has publicly described a future "Unified Agent Protocol" as a central registry to verify AI agents on UPI rails — but described it as a future goal, not something live today. Nothing in Razorpay's current 35+ tool MCP server handles agent identity or reputation.

## The Solution

Ambit is a working, honest preview of that missing layer:

- **Intent-bound commerce** — the agent's proposed cart is checked against what the buyer actually asked for, not just whether it's under budget.
- **Server-side catalog truth** — price, stock, and purchasability are read from the merchant's real catalog, never trusted from LLM output.
- **A deterministic risk engine** — LOW/MEDIUM/HIGH/CRITICAL, computed from velocity, spend anomalies, intent drift, and trust — with zero LLM involvement in the decision.
- **A three-state gate** — Approve, escalate to a human for sign-off, or block — instead of a blunt yes/no.
- **Agent Passport** — a two-layer trust ledger (network-wide reputation + merchant-local history) that dynamically scales an agent's spending authority as it earns — or loses — trust, portable across merchants. (Note: mandates and the audit chain use real cryptographic verification; the trust score is deterministic arithmetic, not independently cryptographically verifiable).
- **Signed mandates & scoped tokens** — cryptographically bounded delegation and single-use payment tokens, in the spirit of AP2 and ACP, adapted for a UPI-based flow.
- **A tamper-evident audit trail** — every decision hash-chained, with PII erasable on request without breaking the chain (DPDP-aligned, via hash commitment).

> *"AI proposes. Code disposes."*

## Why Now

Merchants can't safely let agents transact until they can answer: *is this agent who it claims to be, is this purchase what the buyer actually meant, and has this agent earned the right to spend this much without asking me first?* Today, on UPI rails, nothing answers that. Ambit is a scoped, honest demonstration of what answering it could look like — built to complement Razorpay's payment rails, not replace them.

---

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full technical breakdown.

Human / AI Buyer
│
▼
Agent Core (LLM + RAG) ── proposes intent + cart
│
▼
Output Validation ── schema, real SKU, real stock, real price
│
▼
Mandate Verification ── signed, scoped delegation check
│
▼
Capability Check ── can this agent purchase at all?
│
▼
Gating Layer ── Intent Drift + Risk Engine (LOW/MED/HIGH/CRITICAL)
│
├─ Approve ──────► Payment (scoped single-use token)
├─ Escalate ─────► Human approval queue
└─ Block ────────► No payment, reason logged
│
▼
Audit Chain (tamper-evident) ──► Trust Ledger update (feedback loop)


## Quickstart

```bash
git clone https://github.com/Saparajeeta/Ambit.git
cd Ambit
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env   # fill in your own Razorpay TEST-mode keys, Gemini key, and strong random secrets
python main.py
```

In a second terminal:
```bash
streamlit run dashboard/app.py
```

**To see the full cross-merchant trust demo without needing live API keys or hitting rate limits:**
```bash
python demo_replay_mode.py
```

## Key Workflows to Try

| Scenario | What happens |
|---|---|
| Ask for a product within normal limits | Agent proposes a cart, gate approves it, a real Razorpay test-mode Payment Link is generated |
| Ask for something that drifts from your stated budget/category | Routed to `PENDING_APPROVAL` — visible in the Merchant dashboard's approval queue |
| An agent with a poor trust history tries a large purchase | Its effective spend cap is already lower — smaller purchases trigger escalation sooner |
| A malformed or adversarial payload | Blocked before it ever reaches payment logic — see [`red_team_report.json`](red_team_report.json) |

## Evaluation & Metrics

Ambit is measured, not just demoed. Full methodology in [EVALUATION.md](EVALUATION.md).

| Evaluation | Result | Status |
|---|---|---|
| Gating robustness (19 deterministic boundary-condition tests + 1 prompt-injection/malformed-input test + 6 live adversarial red-team prompts) | Macro F1: **1.00** (20/20) offline, see `red_team_report.json` for live tests | ✅ Current |
| RAG retrieval (34 ground-truth queries) | Precision: **66.0%** · Recall: **98.0%** | ✅ Current |
| Trust score separation (synthetic trustworthy vs. risky agents) | 48-point separation gap, zero overlap | ✅ Current |
| Cart-building accuracy | See report | ⚠️ Pending re-verification post model update |
| LLM-as-judge conversational quality | See report | ⚠️ Pending re-verification post model update |
| Growth metrics (synthetic upsell experiment) | See [`growth_metrics_report.json`](growth_metrics_report.json) | Labeled as directional/synthetic — not a production causal claim |

Two evaluations are explicitly marked pending re-verification rather than silently left stale — see [EVALUATION.md](EVALUATION.md) for why, and [`red_team_report.json`](red_team_report.json) for adversarial robustness results.

## Security

- LLM output is never trusted for price, stock, or authorization — all server-side, all deterministic.
- Per-merchant tenant isolation via hashed API keys.
- Signed, expiring mandates bound to category and spend limits.
- Single-use, scoped payment tokens resistant to replay.
- Tamper-evident, hash-chained audit log; PII erasable via hash commitment without breaking the chain.
- No hardcoded secrets or fallback placeholders — the server refuses to boot without them properly configured.

Full security boundary details in [ARCHITECTURE.md](ARCHITECTURE.md).

## Positioning

**Razorpay provides the payment rails. Ambit is a trust and policy layer that could sit alongside them** — not a replacement, and not a claim that Razorpay lacks agentic capability. Visa, Mastercard, Google, OpenAI, and Stripe are all building comparable trust layers globally; Ambit demonstrates what the equivalent could look like specifically for UPI-based commerce, today.

## Known Limitations

Ambit is a Buildathon prototype, not a production system. Explicitly:

- **Database**: SQLite (WAL mode) — production needs Postgres for real multi-tenant concurrency.
- **Admin auth**: Static token — production needs OAuth 2.0/OIDC.
- **Agent identity**: String-based `agent_id` — production needs real cryptographic signing (JWT/mTLS).
- **Concurrency observability**: Basic `time.time()` instrumentation — production needs proper tracing (OpenTelemetry).
- **Payment execution**: Simulated via Razorpay Payment Links (test mode) — production would integrate directly with UPI Reserve Pay or Route for ledger-to-ledger settlement.
- **PII scope**: Chat payloads currently store raw text — production needs PII scrubbing before storage.

Stated here deliberately — not because they weren't considered, but because a real-launch answer to "what's next" matters more than pretending a prototype is finished.

## Future Work

- Deeper alignment with emerging global agent-identity standards as they stabilize.
- A secondary semantic layer for detecting sophisticated contextual prompt injection beyond structural checks.
- Real cryptographic agent identity, replacing the current string-based abstraction.

---

*Built for the Razorpay AI Buildathon 2026.*