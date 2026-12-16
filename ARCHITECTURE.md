# Ambit: Architecture

> **One rule drives the whole design: the LLM proposes, deterministic code decides.**
> Nothing the model says about identity, price, stock, limits or approval is ever trusted.

## 1. The big picture

```mermaid
flowchart TB
    subgraph Callers
        H["Human in chat"]
        AG["AI agent over HTTP"]
        MCP["AI agent over MCP<br/>(Ambit Guard)"]
    end

    H --> API
    AG --> API
    MCP --> PIPE

    subgraph Ambit
        API["FastAPI<br/>main.py + routes/"] --> PIPE["checkout/service.py<br/>ONE shared pipeline"]
        PIPE --> ID["identity/<br/>agent keys, mandates, budget ledger"]
        PIPE --> GATE["gating/ + trust/<br/>intent, risk, trust score"]
        PIPE --> PR["principals/<br/>buyer policy, freeze, one-time-code approval"]
        PIPE --> PAY["payments/<br/>Razorpay, webhook state machine"]
        PAY --> REC["payments/reconcile.py"]
        PAY --> DSP["disputes/ + attestation/<br/>evidence packs, signed receipts"]
        PAY --> NTF["notifications/<br/>buyer feed, merchant webhooks"]
        ID --> AUD[("audit/<br/>hash-chained log + SQLite")]
        GATE --> AUD
        PAY --> AUD
        INS["insights/<br/>scorecards"] --> AUD
    end

    PAY <--> RZP["Razorpay<br/>(test mode)"]
    DASH["Streamlit dashboard<br/>8 pages"] --> API
```

The HTTP `/chat` route, the merchant approval queue, the buyer's step-up approval and the MCP server all call **the same function**, `process_cart_proposal`. There is no side door with weaker rules.

## 2. Life of a purchase

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent
    participant ID as Identity
    participant V as Validator
    participant M as Mandate + buyer policy
    participant G as Gating + trust
    participant B as Buyer
    participant P as Payments
    participant L as Audit chain

    A->>ID: signed request (key, nonce, timestamp, body hash)
    ID-->>A: reject: unknown, suspended, replayed, tampered, spoofed
    ID->>V: verified agent
    V->>V: schema, real SKU, real stock, real price
    V-->>A: reject hallucinated or invalid carts
    V->>M: validated cart
    M->>M: scope, per-cart limit, budget, daily cap, hours, freeze
    M->>G: within mandate
    G->>G: intent drift, velocity, anomaly, cumulative spend, trust-scaled caps
    alt critical or high risk
        G-->>A: BLOCK (nothing is created)
    else above the buyer's step-up threshold
        G->>B: one-time code
        B->>P: approve
    else low risk
        G->>P: APPROVE
    end
    P->>P: reserve budget, create order, sign receipt
    P-->>A: order + verifiable receipt
    Note over L: every step above is appended to the hash chain
```

## 3. Order lifecycle (webhooks)

Razorpay retries webhooks and does not guarantee order. Ambit applies events **idempotently** (deduplicated on the event id) and **monotonically** (a status never moves backwards).

```mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> ATTEMPTED: payment.authorized
    ATTEMPTED --> PAID: payment.captured
    CREATED --> PAID: captured arrives first
    CREATED --> EXPIRED: no payment in time
    ATTEMPTED --> EXPIRED: no payment in time
    EXPIRED --> PAID: late capture (the money moved)
    PAID --> PAID: refund (NONE, PARTIAL, FULL) and dispute (OPEN, WON, LOST)
```

- **Budget:** order creation *reserves* mandate budget, capture *settles* it, expiry/failure *releases* it, a revoke releases the rest.
- **Reconciliation** compares Razorpay's payment list with Ambit's ledger and heals gaps by replaying the same state machine with synthetic event ids, so healing is idempotent and safe against a late real webhook. Amount mismatches are reported, never auto-healed.

## 4. Components

| Area | Where | What it does |
|---|---|---|
| **Agent identity** | `identity/agents.py`, `identity/client.py` | One Ed25519 key per agent. The signature covers method, path, body hash, key id, timestamp and nonce. The nonce is burned only *after* the signature is valid. |
| **Mandates** | `identity/mandates.py` | HMAC-signed delegation: categories, per-cart limit, total budget, expiry and the buyer's policy (daily cap, orders/day, IST hours, step-up threshold). Editing any of it in the database is detected. |
| **Buyers** | `principals/service.py` | A *principal* owns mandates. Token auth, freeze/unfreeze, one-time-code approvals (HMAC-stored, 10 min, 3 tries, then locked). The merchant approval route refuses these. |
| **Gating** | `gating/limits.py` | Intent drift, velocity, spend anomaly, cumulative spend in a rolling window (anti cart-splitting), trust-scaled caps, LOW to CRITICAL risk with reason codes. |
| **Trust ledger** | `trust/ledger.py` | Network-wide passport plus merchant-local history (formula below). Lost disputes lower it. |
| **Payments** | `payments/` | Razorpay client (**fails closed**), webhook state machine, refunds, reconciliation, lost-dispute circuit breaker. |
| **Receipts** | `attestation/receipts.py` | Compact EdDSA JWS binding agent key, mandate terms, cart hash, decision and audit-chain entry. Verifiable offline using `/.well-known/jwks.json`. |
| **Disputes** | `disputes/evidence.py` | Evidence pack: signature re-verified at pack time, mandate scope, original instruction, decision trace, buyer consent, payment timeline. Scored STRONG / MODERATE / WEAK, sealed with an HMAC. |
| **Notifications** | `notifications/service.py` | Buyer feed and a durable merchant outbox: signed (`t=..,v1=..`), exponential backoff, SSRF guard on registration. |
| **Insights** | `insights/service.py` | Funnel, value protected, block reasons, dispute-rate alert, per-agent GOOD / WATCH / RESTRICT. |
| **MCP** | `mcp_server.py` | "Ambit Guard": `search_catalog`, `submit_cart` (arguments covered by the signature), `get_order_status`, `check_agent_standing`, `verify_receipt`. |
| **Audit** | `audit/logger.py` | Every event SHA-256 chained to the previous one. PII is stored outside the hash (hash commitment), so it can be erased without breaking the chain. |

### Trust score

```
score            = 50 + min(success_weighted, 40) - penalty_weighted
success_weighted = (clean / total) * min(total, 20) * 2
penalty_weighted = (blocked * 15 + flagged * 5) * recency_factor
recency_factor   = max(0.5, 1.0 - days_since_last_violation * 0.1)
effective        = network_score * w + local_score * (1 - w)        # w is merchant-configurable
```

Every score is returned with a human-readable breakdown, never a bare number.

### Liability attribution

Computed *after* the decision, and it never influences it.

| Bucket | Meaning |
|---|---|
| `USER_STEP_UP_APPROVED` | The buyer personally approved with a one-time code: the strongest dispute evidence. |
| `AGENT_WITHIN_MANDATE` | Agent purchase approved inside the baseline limits. |
| `AGENT_TRUST_ESCALATED` | Approved *because* trust unlocked a higher cap. |
| `MANUAL_OVERRIDE` | A merchant admin approved it from the queue. |
| `MERCHANT_CONFIGURATION` | Human purchase under the merchant's static limits. |

## 5. Security boundaries

- Tenant isolation: per-merchant API keys, hashed, checked before any logic.
- No secret has a code-level fallback. The server refuses to boot without `ADMIN_TOKEN`, `MANDATE_SECRET_KEY` and `RAZORPAY_WEBHOOK_SECRET`.
- Webhooks are HMAC-verified on the raw body before anything is trusted.
- Prompt-injection attempts are logged, but the real guarantee is downstream: validation and gating never trust model output.
- If Gemini times out, the system returns a safe fallback reply and an empty cart. It never guesses.

## 6. Data model (SQLite, WAL)

`agent_keys` · `agent_nonces` · `agent_mandates` · `principals` · `orders` · `webhook_events` · `pending_approvals` · `notifications` · `merchant_webhooks` · `agent_passport` · `agent_identities` · `merchant_config` · `transaction_tokens` · `idempotency_keys` · `logs` (hash-chained) · `chat_history`

## 7. Design choices

- **Why ordering matters in identity:** the nonce is consumed only after signature verification, so an unauthenticated caller cannot exhaust nonces.
- **Why a budget ledger:** it enforces the *block and debit* shape of UPI Reserve Pay at the merchant tier, until a real SBMD block is available.
- **Why simulation is opt-in:** an early version silently returned a fake successful link when Razorpay was down. That path is gone.
- **Deliberately not adopted:** ERC-8004 / x402. Razorpay's rails are UPI/NPCI, not blockchain, so a blockchain identity layer would be a mismatch.

Prototype limits (SQLite, static admin token, in-process rate limits, no key rotation) are listed in the [README](README.md#honest-limits).
