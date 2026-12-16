# Ambit — Trust Infrastructure for Agentic Commerce

**When an AI agent spends money on someone's behalf, how much should it be trusted — today, versus after a hundred clean transactions?**

Ambit is a deterministic policy and trust layer sitting between autonomous AI buying agents and payment execution. The agent proposes; code disposes. Every transaction is validated against a live catalog, checked against the buyer's original intent, scored against a portable trust ledger, and routed to auto-approval, human sign-off, or a hard block — explainable, auditable, and never decided by the LLM itself.

Built for the **Razorpay AI Buildathon 2026**, Track: *AI Growth & Agentic Commerce*.

![Ambit end-to-end demo: identity, buyer step-up, receipts, reconciliation, disputes, circuit breaker](docs/demo.gif)

<sub>The GIF is the real output of `python demo_agent_lifecycle.py` (no keys, no network). Regenerate it with `python tools/make_demo_gif.py`.</sub>

---

## The Problem

AI agents are becoming buyers, not just assistants. Razorpay's own live pilots (Zomato, Swiggy, bigbasket, Vi) already let agents complete purchases inside a chat, backed by UPI Reserve Pay's pre-authorized execution. That solves *whether a payment can happen at all*. It does not solve the layer above it: **whether this specific agent's specific proposed purchase should be allowed to reach that point** — given the merchant's rules, the buyer's original intent, and what this agent has actually done before.

Globally, this exact gap is an active race: Visa (Trusted Agent Protocol, Agent Score), Mastercard (Agent Pay, Verifiable Intent), Google (AP2's cryptographic mandates), OpenAI/Stripe (ACP's scoped tokens), and Experian (Agent Trust / KYA) are all building pieces of it. NPCI has publicly described a future "Unified Agent Protocol" as a central agent-verification registry — a future goal, not something live today. Nothing in Razorpay's current 35+ tool MCP server handles agent identity or reputation.

## The Gap Ambit Fills (and the real incident it prevents)

Three things are true today:

1. **Razorpay's MCP server gives an agent raw money-moving tools** (`create_order`, `create_payment_link`, `initiate_payment`, `capture_payment`, `create_refund` ...). Whoever holds the API key *is* the agent. There is no per-agent identity, spending mandate, or "does this match what the human asked for?" check.
2. **UPI Reserve Pay / NPCI agentic payments bound the *bank-side* authorisation** (a blocked limit per merchant that the user can revoke). The merchant still needs to know, *per cart*, whether to let a given agent spend against it, and what to tell the bank when the customer says "I never ordered that".
3. **Agent-initiated chargebacks have no playbook.** When a dispute (`payment.dispute.created`) arrives for an order an AI placed, the merchant has to prove who authorised it, within what scope, and that the cart matched the buyer's request. Today that evidence is scattered across chat logs and LLM traces.

Ambit's control plane closes exactly those gaps with deterministic code:

| Real-world failure | What Ambit does |
|---|---|
| A rogue / spoofed agent reuses another agent's `agent_id` string | **Ed25519 signed requests**: key registered per agent, body-hash + nonce + timestamp signed, replay-protected; spoofing and tampering are rejected before any logic runs |
| An agent splits Rs 9,000 of spend into small carts, or rotates session ids | **Cumulative guard keyed on the agent's identity**, plus a **mandate budget ledger** (reserve -> settle -> release) so total spend can never exceed what the human delegated |
| A buyer revokes consent / an agent misbehaves | **Instant kill switch** (agent key ACTIVE/SUSPENDED/REVOKED) and **mandate revoke**, which releases the unspent hold |
| Razorpay retries webhooks, or delivers `authorized` after `captured` | **Idempotent, monotonic order state machine** (event-id de-duplication, no state regression, late-capture handling) |
| A payment is disputed | **Dispute -> trust loop** (a lost dispute lowers the agent's network trust and headroom) and a **sealed evidence pack** with an honest CONTEST / ACCEPT recommendation |
| Razorpay is down | **Fail-closed**: the old behaviour of silently returning a fake successful link is gone; simulation exists only when `AMBIT_SIMULATE_PAYMENTS=true` and is labelled |

## Who needs what (and what Ambit prototypes for each)

Agentic payments only work when *every* party in the chain gets something it can rely on:

| Party | Their real problem | What Ambit ships |
|---|---|---|
| **The buyer** (consumer fintech view, e.g. Slice-style controls) | "I let an agent shop for me. I want my *own* limits, a say on big purchases, and a panic button - not just the merchant's rules." | **Mandate policy** (daily cap, orders/day, allowed hours in IST, step-up threshold) bound into the mandate signature; **step-up approval** with a one-time code (10 min, 3 attempts) that the merchant cannot override; **freeze** all agents; **notification feed** and activity log |
| **The network / issuer** (Mastercard Agent Pay / Verifiable Intent view) | "Was this really agent-initiated? What did the human authorise? Does the cart match?" | **Verifiable-intent receipts**: Ed25519 JWS binding instruction hash -> agent key -> mandate terms -> cart hash -> decision -> audit-chain entry; public key at `/.well-known/jwks.json`; verify offline or via `POST /receipts/verify` (with order/amount binding checks) |
| **The merchant / PSP** (Razorpay view) | "Webhooks get missed. Disputes arrive weeks later. I need to know which agents make me money and which are a risk, and my own systems need events." | **Reconciliation engine** (missed capture, amount mismatch, duplicate capture, refund drift, paid-without-capture; auto-heals through the real webhook state machine); **agent scorecards + insights**; **signed outbound webhooks** with a retrying outbox and an SSRF guard; **dispute circuit breaker** (agent auto-suspended after repeated lost disputes) |
| **Everyone, when something goes wrong** | "Who is liable?" | A buyer step-up is the strongest evidence (`USER_STEP_UP_APPROVED`, the 3-D-Secure effect); the sealed evidence pack now includes buyer consent and the receipt |

## The Solution

Ambit assumes the LLM is adversarial by default, not well-behaved by default. It intercepts every proposed cart and:

- **Validates against real state** — SKU, price, and stock are read from the merchant's actual catalog server-side; the LLM's claims about any of these are never trusted.
- **Checks intent, not just budget** — a proposed cart is compared against what the buyer actually asked for (category, purpose, amount), catching drift a pure spend-cap check would miss. Upsell recommendations are evaluated separately so legitimate cross-sell isn't penalized as drift.
- **Scores risk deterministically** — velocity, spend anomalies, and low trust combine into an explicit LOW/MEDIUM/HIGH/CRITICAL risk level, with zero LLM involvement in the decision.
- **Gates in three states, not two** — Approve, escalate to a human, or block — instead of a blunt yes/no.
- **Maintains an Agent Passport** — a two-layer trust ledger (network-wide reputation + merchant-local history) that dynamically scales an agent's spending authority as it earns, or loses, trust — portable across merchants.
- **Uses signed mandates and scoped payment tokens** — cryptographically bounded delegation and single-use payment tokens, in the spirit of Google's AP2 and OpenAI/Stripe's ACP, adapted for a UPI-based flow.
- **Keeps a tamper-evident audit trail** — every decision hash-chained; customer PII is erasable on request without breaking the chain (DPDP-aligned, via hash commitment).
- **Prevents cart-splitting** — a session's cumulative spend within a rolling window is tracked, not just each individual request, closing a real bypass found during our own red-team testing (see [EVALUATION.md](EVALUATION.md)).

> *"AI proposes. Code disposes."*

## Why Now

Merchants can't safely let agents transact until they can answer: *is this agent who it claims to be, is this purchase what the buyer actually meant, and has this agent earned the right to spend this much without asking me first?* Today, on UPI rails, nothing answers that. Ambit is a scoped, honest demonstration of what answering it could look like — built to complement Razorpay's payment rails, not replace them.

**Why Liability Attribution Matters:** Trust and liability remains the #1 barrier to agentic commerce, cited by 87% of surveyed CTOs and heads of payments in 2026. This isn't a theoretical problem; Amex, Visa, and Mastercard have all shipped agent-transaction trust and protection products in 2026. Ambit provides a deterministic Liability Attribution Ledger to clearly define who bears responsibility for an agent-initiated transaction in a dispute.

---

## Architecture

Full technical breakdown in [ARCHITECTURE.md](ARCHITECTURE.md).

```
 Agent (LLM + RAG)  --signed request (Ed25519)-->  Ambit
                                                     |
   1 Identity       verify key, timestamp window, nonce, body digest; kill switch
   2 Validation     schema, real SKU, real stock, real price (LLM never trusted)
   3 Mandate        signed scope + per-cart limit + cumulative BUDGET (reserve)
   4 Capability     may this agent purchase at all?
   5 Gating         intent drift + risk engine + cumulative (anti cart-splitting)
                        |-- APPROVE  -> Razorpay order (notes carry agent + mandate)
                        |-- ESCALATE -> human queue -> /admin/approve (MANUAL_OVERRIDE)
                        `-- BLOCK    -> nothing is created, reason logged
                                                     |
 Razorpay webhooks --HMAC verified, event-id deduped--> order state machine
   payment.authorized/captured/failed, refund.*, payment.dispute.*   (any order, any number of times)
        |-- captured  -> settle budget hold      |-- failed/expired -> release hold
        `-- dispute   -> trust penalty + sealed evidence pack (signature, mandate, intent, audit chain)
                                                     |
                        Tamper-evident audit chain  <-- every step above
```

The same pipeline (`checkout/service.py::process_cart_proposal`) serves the HTTP `/chat` endpoint, the admin approval queue, and the **Ambit Guard MCP server** (`mcp_server.py`), so there is no side door.

## Quickstart

```bash
git clone https://github.com/Saparajeeta/Ambit.git
cd Ambit
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env   # fill in your own Razorpay TEST-mode keys, Gemini key, and strong random secrets
# AMBIT_SIMULATE_PAYMENTS=true lets you run the full flow without Razorpay credentials (orders are labelled "simulated")
python main.py
```

In a second terminal:
```bash
streamlit run dashboard/app.py
```

**The 60-second tour (no keys, no network, no server):**
```bash
python demo_agent_lifecycle.py     # identity -> mandate -> signed purchase -> attacks -> webhooks -> dispute evidence -> kill switch
python -m pytest tests -q          # 138 tests, including the end-to-end lifecycle
```

**To see the full cross-merchant trust demo without live API keys or rate limits:**
```bash
python demo_replay_mode.py
```

**To see autonomous agent-to-agent commerce** — an AI buyer negotiating directly with Ambit, no human in the loop:
```bash
python demo_ai_buyer.py
```

## The Dashboard

The dashboard has eight views:

| View | What it shows |
|---|---|
| **Commerce** | Live conversational checkout, transaction review, approval decisions in real time |
| **Growth** | Commerce funnel from actual recorded events, plus synthetic upsell experiments — clearly labeled as directional, not causal claims |
| **Trust** | Agent Passport lookup — identity, capabilities, network trust score, verification status |
| **Merchant** | Catalog-based Agent Readiness score, with a breakdown of what to fix to be more discoverable to AI buyers |
| **Operations** | Pending approvals queue, live audit trail, admin controls |
| **Insights** | Agent GMV, approval rate, blocked-cart value, why carts were blocked, dispute-rate alert, agent scorecard with recommended action |
| **Buyer App** | The person's view: freeze button, approvals that need *their* one-time code, mandates with today's usage, activity and notifications |
| **Control Plane** | Registered agents + kill switch, mandates with budgets and revoke, orders and refunds, webhook event log, sealed dispute evidence packs, reconciliation runner, receipt verifier, merchant event outbox |

## Control-Plane API (new)

| Endpoint | Purpose |
|---|---|
| `POST /admin/agents/register` | Bind an agent id to an Ed25519 public key (1 key = 1 agent) |
| `POST /admin/agents/{id}/status` | Kill switch: `ACTIVE` / `SUSPENDED` / `REVOKED` |
| `POST /admin/mandates/issue` | Signed mandate with `max_spend_inr` per cart and optional `budget_inr` total |
| `POST /admin/mandates/{id}/revoke` | Revoke and release the unspent budget hold |
| `POST /webhooks/razorpay` | HMAC-verified, idempotent, order-independent lifecycle events (payment, refund, dispute) |
| `POST /payments/verify` | Razorpay Standard Checkout signature verification |
| `POST /admin/orders/{id}/refund` | Refund through Razorpay, with budget re-credit |
| `GET /admin/disputes/{order_or_payment_id}/evidence-pack` | Sealed evidence pack (JSON, or `?format=markdown` letter) |
| `POST /admin/evidence-pack/verify` | Detect any edit to a pack after sealing |
| `POST /admin/principals` | Create a buyer (returns their token once) |
| `GET/POST /principals/{id}/...` | Buyer API: `me`, `mandates`, `approvals`, `approvals/{id}/decide` (OTP), `freeze` / `unfreeze`, `mandates/{id}/revoke`, `notifications`, `activity` |
| `POST /admin/mandates/issue` | now takes `principal_id` and `policy` (`daily_cap_inr`, `max_txn_per_day`, `allowed_hours_ist`, `step_up_above_inr`) |
| `GET /.well-known/jwks.json` | Public key for receipt verification |
| `GET /orders/{id}/receipt`, `POST /receipts/verify` | Fetch (merchant/admin) and verify (public) a verifiable-intent receipt |
| `POST /admin/webhooks`, `POST /admin/outbox/flush`, `GET /admin/notifications` | Signed outbound merchant webhooks (`X-Ambit-Signature: t=..,v1=..`) with retry/backoff |
| `POST /admin/reconciliation/run` | Diff Razorpay's payments (live fetch or uploaded export) against Ambit; optional auto-heal |
| `GET /admin/insights` | Funnel, value, block reasons, dispute-rate alert, per-agent scorecard with recommended action |

**Ambit Guard (MCP)** — `python mcp_server.py` exposes `search_catalog`, `submit_cart`, `get_order_status`, `check_agent_standing`. Point agents here instead of handing them raw Razorpay payment tools. `AgentSigner.sign_tool_call` signs each call.

Older scripts (`demo_ai_buyer.py`, `demo_replay_mode.py`, `red_team_tests.py`, `eval/*`) call `/chat` with a bare `agent_id`; run the server with `AMBIT_AGENT_AUTH=permissive` for those. Production should stay on `enforce`.

Config switches: `AMBIT_SIMULATE_NOTIFICATIONS` (demo only: exposes the step-up OTP in the buyer feed), `AMBIT_AUTO_SUSPEND_LOST_DISPUTES` (default 2, 0 disables), `AMBIT_DISPUTE_RATE_ALERT` (default 0.01), `AMBIT_ATTESTATION_KEY_B64` (dedicated receipt-signing seed), `AMBIT_ALLOW_INSECURE_WEBHOOKS` (dev only), `AMBIT_AGENT_AUTH=enforce|permissive` (default `enforce`; `permissive` accepts unsigned legacy callers but flags them), `AMBIT_SIMULATE_PAYMENTS`, `AMBIT_CUMULATIVE_WINDOW_MIN` (default 60), `AMBIT_ADMIN_RPM`, `AMBIT_DB_PATH`.

## Key Workflows to Try

| Scenario | What happens |
|---|---|
| Ask for a product within normal limits | Agent proposes a cart, gate approves it, a real Razorpay test-mode checkout is generated |
| Ask for something that drifts from budget/category | Routed to `PENDING_APPROVAL` — visible in the Operations queue |
| An agent with a poor trust history tries a large purchase | Its effective spend cap is already lower — escalation triggers sooner |
| Several small purchases that together exceed a limit | Caught by session-level cumulative tracking, not just per-request checks |
| A malformed or adversarial payload | Blocked before it ever reaches payment logic — see [`red_team_report.json`](red_team_report.json) |

## System in Action

### Conversational Commerce & Transaction Review
The agent proposes a cart; every check — identity, limit, intent match, price, policy — is shown before a decision is reached.
![Chat and Transaction Review](screenshots/chat_transaction_review.png)

### Payment Completion
A real Razorpay test-mode checkout, completed end to end.
![Payment Successful](screenshots/payment_successful.png)

### Growth — Measured, Not Assumed
Recommendation intelligence honestly reports "insufficient data" when there isn't enough to say something — and every experiment states its own limitations inline.
![Growth and Experiments](screenshots/growth_experiments.png)

### Agent Passport
Identity, capabilities, and portable trust score for any agent in the network.
![Trust Infrastructure](screenshots/trust_passport.png)

### Operations & Audit Trail
Every decision, timestamped and reasoned, with a live approval queue.
![Operations](screenshots/operations_audit.png)

### Catalog Wind Tunnel (Growth)
A directional A/B simulation harness that tests whether an AI-rewritten product listing performs better with synthetic AI buyer agents than the current listing, before any changes are made to the live catalog. It is a directional/synthetic prototype and not evidence of real-world causal conversion lift. See the results in [`eval_reports/wind_tunnel_report.json`](eval_reports/wind_tunnel_report.json).

## Evaluation & Metrics

Ambit is measured, not just demoed. Full methodology, including what's still pending and why, in [EVALUATION.md](EVALUATION.md).

| Evaluation | Result |
|---|---|
| Gating robustness (offline harness) | Macro F1: **1.00** — see [`eval_reports/offline_eval_report.json`](eval_reports/offline_eval_report.json) for the exact scenario breakdown |
| Live adversarial red-team | See [`red_team_report.json`](red_team_report.json) |
| RAG retrieval (34 ground-truth queries) | Precision: **66.0%** · Recall: **98.0%** |
| Trust score separation (synthetic trustworthy vs. risky agents) | 48-point separation, zero overlap |
| Growth (synthetic upsell experiment, n=8 sessions) | Avg cart value uplift: **+₹1,499.50** · Attach rate uplift: **+0.50** — explicitly labeled directional/synthetic, not a production causal claim |
| Cart-building accuracy & LLM-as-judge | See [EVALUATION.md](EVALUATION.md) for current status |

## Security

- LLM output is never trusted for price, stock, or authorization — all server-side, all deterministic.
- Per-merchant tenant isolation via hashed API keys.
- Signed, expiring mandates bound to category and spend limits.
- Single-use, scoped payment tokens; real idempotency-key deduplication for retries.
- Ed25519 per-agent request signatures with nonce replay protection and a 5-minute timestamp window (`AMBIT_AGENT_CLOCK_SKEW_SECONDS`); constant-time admin token comparison; HTML-escaped checkout pages; no client-supplied amounts on `/pay`.
- Webhooks: HMAC-verified on the raw body, de-duplicated on `X-Razorpay-Event-Id`, tolerant of out-of-order delivery (as Razorpay documents).
- Fail-closed payments: a Razorpay outage never yields a fake success.
- Session-level cumulative spend tracking (prevents cart-splitting).
- Tamper-evident, hash-chained audit log; PII erasable via hash commitment without breaking the chain.
- No hardcoded secrets or fallback placeholders — the server refuses to boot without them properly configured.

## Positioning

**Razorpay provides the payment rails. Ambit is a trust and policy layer that could sit alongside them** — not a replacement, and not a claim that Razorpay lacks agentic capability. Visa, Mastercard, Google, OpenAI, and Stripe are all building comparable trust layers globally; Ambit demonstrates what the equivalent could look like specifically for UPI-based commerce, today.

### Deliberately Not Adopted: ERC-8004 / x402

These represent a blockchain-native approach to agent identity. Ambit stays within UPI/NPCI-compatible, non-blockchain infrastructure, since that reflects Razorpay's actual production rails — adopting a blockchain identity layer here would be a domain mismatch, not a strength.

## Known Limitations

Ambit is a Buildathon prototype, not a production system:

- **Database**: SQLite (WAL mode) — production needs Postgres for real multi-tenant concurrency.
- **Admin auth**: Static token — production needs OAuth 2.0/OIDC.
- **Tenant isolation**: Environment-variable keys — production needs a dedicated KMS and row-level database security.
- **Agent identity**: Ed25519 request signing is implemented; key registration is operator-driven (no self-service enrolment, key rotation or hardware attestation yet), and `AMBIT_AGENT_AUTH=permissive` exists for migration.
- **Simulation**: without `AMBIT_SIMULATE_PAYMENTS=true` and real test keys, no order can be created (by design). Disputes are exercised via signed webhook fixtures, not live Razorpay disputes.
- **Rate limits**: in-memory (per process); production needs a shared store.
- **Notifications**: the buyer feed is in-app only; real SMS/push delivery of the step-up code is a gateway integration (the OTP is deliberately never returned by the API unless `AMBIT_SIMULATE_NOTIFICATIONS=true`). The webhook outbox is flushed by an endpoint/cron, not a resident worker.
- **Receipts**: one active signing key (no rotation / key-set history yet). The receipt format is Ambit's own (`ambit.verifiable-intent/v1`), modelled on the intent/mandate ideas in AP2 and card-network agent programs; it is not an adopted standard.
- **Reconciliation**: depends on Razorpay's payments list API; settlements and fees are not reconciled yet.
- **Observability**: Basic `time.time()` instrumentation — production needs proper tracing (OpenTelemetry).
- **PII scope**: Raw chat payloads are currently stored — production needs PII scrubbing before storage.

Stated here deliberately — a real answer to "what's next" matters more than pretending a prototype is finished.

## Future Work

- Deeper alignment with global agent-identity standards as they stabilize.
- A secondary semantic layer for sophisticated contextual prompt injection detection beyond structural checks.
- Map the mandate budget onto a real UPI Reserve Pay / SBMD block when Razorpay opens it beyond early access.
- Agent key rotation, self-service enrolment and agent registries aligned with NPCI's framework once it is published (reported as on hold, not confirmed).
- Postgres + a shared nonce / rate-limit store.

---

*Built for the Razorpay AI Buildathon 2026.*