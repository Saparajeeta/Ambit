# Ambit — System Architecture

Ambit is an application-level gating and trust-enforcement layer between autonomous AI buying agents and payment execution. Deterministic, merchant-defined boundaries are enforced before any payment is attempted — the LLM proposes, it never decides.

## Request Flow

```mermaid
sequenceDiagram
    participant B as Human / AI Buyer
    participant A as Agent Core (LLM + RAG)
    participant V as Output Validator
    participant M as Mandate Verification
    participant C as Capability Check
    participant G as Gating Layer (Intent + Risk + Cumulative Spend)
    participant P as Payment (Razorpay)
    participant L as Trust Ledger
    participant Au as Audit Chain

    B->>A: Natural language request
    A->>A: Semantic catalog search (ChromaDB RAG)
    A->>V: Proposes intent + cart

    V->>V: Validate schema, real SKU, real stock, real price
    alt Invalid / hallucinated output
        V-->>B: Rejected, no further processing
        V->>Au: Log AGENT_OUTPUT_INVALID
    end

    V->>M: Validated cart
    M->>M: Verify signed mandate (scope, spend, expiry)
    alt Mandate invalid or missing
        M-->>B: BLOCKED — mandate violation
        M->>Au: Log MANDATE_VIOLATION
    end

    M->>C: Check agent capability (CAN_PURCHASE, etc.)
    alt Capability restricted
        C-->>B: BLOCKED — capability violation
        C->>Au: Log CAPABILITY_VIOLATION
    end

    C->>G: Cart + intent
    G->>L: Fetch effective trust score (network + local blend)
    L-->>G: Trust score, scales spend/escalation caps
    G->>G: Add session's cumulative recent spend (cart-splitting guard)
    G->>G: Check intent drift, velocity, amount anomaly
    G->>G: Assess risk: LOW / MEDIUM / HIGH / CRITICAL

    alt CRITICAL or HIGH risk, or over escalation cap
        G-->>B: BLOCKED
        G->>Au: Log decision + reasons
    else Over auto-approve cap, or MEDIUM risk
        G-->>B: PENDING_APPROVAL — routed to human queue
        G->>Au: Log decision + reasons
    else Within limits, LOW risk
        G->>P: Create scoped, single-use payment token → checkout
        P-->>G: Payment confirmation
        G-->>B: APPROVED
        G->>Au: Log CLEAN transaction
    end

    Au-->>L: Feedback loop — update trust score from real outcome
```

## Core Components

**Agent Core** (`agent/agent.py`) — Gemini-powered, retrieves relevant catalog items via ChromaDB, proposes a structured `{intent, cart_items, reasoning, reply_to_user}` object. Native function calling is explicitly disabled — there is no function-calling attack surface in this implementation. Never sees or sets prices; never has write access to any business rule.

**Output Validator** — rejects malformed schemas, hallucinated SKUs, non-purchasable items, and quantities exceeding real stock, before anything reaches gating.

**Mandate Verification** (`main.py`) — HMAC-signed delegation objects (agent_id, merchant_id, allowed categories, max spend, expiry), inspired by Google AP2's cryptographic mandates. An agent without a valid mandate cannot transact.

**Capability Check** — explicit, merchant-configurable permission set per agent (`CAN_SEARCH`, `CAN_PURCHASE`, etc.), defaulting safely to full access unless a merchant opts into restriction.

**Gating Layer** (`gating/limits.py`) — fully deterministic. Combines:
- *Intent Drift* — does the proposed cart still match what the buyer originally asked for? Upsell-mode recommendations are evaluated against the primary item only, so legitimate cross-sell isn't penalized as drift.
- *Session-level cumulative spend* — a rolling-window sum of a session's recently approved transactions, added to the current request's total before checking caps. This closes a cart-splitting bypass found during red-team testing (see [EVALUATION.md](EVALUATION.md)).
- *Risk Engine* — velocity, spend anomalies vs. historical average, low-trust agents, mapped to LOW/MEDIUM/HIGH/CRITICAL with explicit reason codes.
- *Trust-scaled caps* — spend and escalation ceilings scale between merchant-configured floor/ceiling based on the agent's current effective trust score.

**Agent Passport / Trust Ledger** (`trust/ledger.py`) — two layers: a network-wide passport (portable across merchants) and a merchant-local identity.

score = 50 + min(success_rate_weighted, 40) − penalty_weighted

success_rate_weighted = (clean / total) × min(total, 20) × 2
penalty_weighted = (blocked × 15 + flagged × 5) × recency_factor
recency_factor = max(0.5, 1.0 − days_since_last_violation × 0.1)


Effective score for gating = `(network_score × network_weight) + (local_score × (1 − network_weight))`, merchant-configurable. The score is persisted to the database on every update — not just computed on demand — so any direct lookup (including the Agentic Directory endpoint) always reflects the agent's real current standing. Every score returns with a human-readable breakdown, never a bare number.

**Payment** (`payments/razorpay_client.py`) — Razorpay, test mode. Scoped single-use transaction tokens (inspired by OpenAI/Stripe ACP) prevent replay while preserving idempotency for legitimate retries. A separate `Idempotency-Key` header, when supplied, deduplicates identical requests entirely — a repeated request returns the original cached response rather than reprocessing.

**Audit Chain** (`audit/logger.py`) — every event SHA-256 hash-chained to the previous entry; tampering is independently detectable via `/admin/verify-audit-integrity`. Customer PII is stored separately from what's hashed (hash commitment / crypto-shredding), so it can be deleted on request (DPDP-aligned) without invalidating the chain's integrity.

**Autonomous Buyer Agent** (`buyer_agent/`, `demo_ai_buyer.py`) — a second, independent Gemini agent representing an AI buyer with its own goal and budget, calling the exact same `/chat` endpoint as a human — no privileged path, no special treatment. Proves the gating layer holds regardless of who, or what, is on the other end of the request.

**Agentic Directory** (`GET /directory/agent/{id}`) — pre-transaction lookup of an agent's standing, inspired by Visa's Agentic Directory concept.

**Merchant Agent-Readiness** (`growth/readiness.py`) — a structural heuristic score (metadata completeness, inventory freshness, purchasability, category tagging) computed directly from the merchant's real catalog data — not a learned or semantic quality signal.

**Catalog Wind Tunnel** (`eval/wind_tunnel.py`) — a directional A/B simulation harness that reuses the synthetic buyer simulation pattern from `growth_metrics.py`. It temporarily injects an AI-rewritten product listing (in-memory, without permanently mutating the catalog) to measure synthetic conversion lift. This sits *alongside* the trust/gating layer as a Growth feature, without modifying or bypassing any core security controls.

## Security Boundaries

- Tenant isolation: every `/chat` call requires a per-merchant key, hashed and verified before any logic runs.
- No secret ever has a code-level fallback — the server refuses to boot if `ADMIN_TOKEN`, `MANDATE_SECRET_KEY`, or `RAZORPAY_WEBHOOK_SECRET` are missing or match a known placeholder.
- Webhook signatures are HMAC-verified before any event is trusted.
- Rate limiting on both `/chat` (per-session and per-IP) and admin endpoints.
- Prompt injection attempts are flagged and logged — the actual safety guarantee is downstream: deterministic validation and gating never trust LLM output, injected or not.

## Failure Modes

If the Gemini API times out or errors mid-request, `agent.py`'s call is wrapped in a bounded timeout with exponential backoff on retryable errors (rate limits, transient unavailability). If it still cannot complete, the system returns a safe, explicit fallback reply and an empty cart — it never hangs indefinitely, and it never guesses at what the agent might have intended. No cart, no gating decision, and no payment are ever produced from an incomplete or failed LLM call.

## Liability Attribution Ledger

Every approved transaction is deterministically classified into one of four liability buckets, computed *after* a gating decision is made (the field never influences the decision itself):

1. **`AGENT_WITHIN_MANDATE`**: Agent-initiated (`ai_buyer`, `mcp_agent`), approved without needing trust-based cap escalation (cart value ≤ baseline floor).
2. **`AGENT_TRUST_ESCALATED`**: Agent-initiated, approved *specifically* because the trust score unlocked a cap above the baseline floor.
3. **`MERCHANT_CONFIGURATION`**: Human-initiated (`human`), relying purely on the merchant's static configured limits. (By construction, agent transactions can never bypass their mandates to fall into this category).
4. **`MANUAL_OVERRIDE`**: Admin-approved from the pending queue.

This field (`liability_determination`) is appended to the tamper-evident hash chain in a backward-compatible manner.

## Data Model (SQLite, WAL mode)

`merchant_config` · `agent_passport` (network) · `agent_identities` (local) · `agent_mandates` · `transaction_tokens` · `idempotency_keys` · `pending_approvals` · `logs` (hash-chained audit) · `chat_history`

## Deliberately Not Adopted

**ERC-8004 / x402** (blockchain-based agent identity) — Razorpay's rails are UPI/NPCI-based, not blockchain. Adopting a blockchain identity layer here would be a domain mismatch, not a strength.

## Production Gaps

See "Known Limitations" in [README.md](README.md) — database, auth, tenant isolation, agent identity, observability, and PII handling all have named, specific production-readiness gaps.
