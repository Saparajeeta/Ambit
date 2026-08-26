# Ambit — System Architecture

Ambit is an application-level gating and trust-enforcement layer sitting between autonomous AI buying agents and payment execution. Deterministic, merchant-defined boundaries are enforced before any payment is attempted — the LLM proposes, it never decides.

## Request Flow

```mermaid
sequenceDiagram
    participant B as Human / AI Buyer
    participant A as Agent Core (LLM + RAG)
    participant V as Output Validator
    participant M as Mandate Verification
    participant C as Capability Check
    participant G as Gating Layer (Intent + Risk Engine)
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
    G->>G: Check intent drift, velocity, amount anomaly
    G->>G: Assess risk: LOW / MEDIUM / HIGH / CRITICAL

    alt CRITICAL or HIGH risk, or over escalation cap
        G-->>B: BLOCKED
        G->>Au: Log decision + reasons
    else Over auto-approve cap, or MEDIUM risk
        G-->>B: PENDING_APPROVAL — routed to human queue
        G->>Au: Log decision + reasons
    else Within limits, LOW risk
        G->>P: Create scoped, single-use payment token → Payment Link
        P-->>G: Payment link
        G-->>B: APPROVED
        G->>Au: Log CLEAN transaction
    end

    Au-->>L: Feedback loop — update trust score from outcome
```

## Core Components

**Agent Core** (`agent/agent.py`) — Gemini-powered, retrieves relevant catalog items via ChromaDB, proposes a structured `{intent, cart_items, reasoning, reply_to_user}` object. Never sees or sets prices; never has write access to any business rule.

**Output Validator** — rejects malformed schemas, hallucinated SKUs, non-purchasable items, and quantities exceeding real stock, before anything reaches gating.

**Mandate Verification** (`main.py`) — HMAC-signed delegation objects (agent_id, merchant_id, allowed categories, max spend, expiry), inspired by Google AP2's cryptographic mandates. An agent without a valid mandate cannot transact.

**Capability Check** — explicit, merchant-configurable permission set per agent (`CAN_SEARCH`, `CAN_PURCHASE`, etc.), defaulting safely to full access unless a merchant opts into restriction.

**Gating Layer** (`gating/limits.py`) — fully deterministic. Combines:
- *Intent Drift* — does the proposed cart still match what the buyer originally asked for (category, budget)? Upsell-mode recommendations are evaluated separately so legitimate cross-sell isn't penalized as drift.
- *Risk Engine* — velocity, spend anomalies vs. historical average, low-trust agents, all mapped to LOW/MEDIUM/HIGH/CRITICAL with explicit reason codes.
- *Trust-scaled caps* — spend and escalation ceilings scale between merchant-configured floor/ceiling based on the agent's current effective trust score.

**Agent Passport / Trust Ledger** (`trust/ledger.py`) — two layers: a network-wide passport (portable across merchants) and a merchant-local identity. Note: The trust score itself is a deterministic arithmetic scalar, not an independently cryptographically verifiable credential (unlike the audit log and mandates). Formula:

score = 50 + min(success_rate_weighted, 40) − penalty_weighted

success_rate_weighted = (clean / total) × min(total, 20) × 2
penalty_weighted = (blocked × 15 + flagged × 5) × recency_factor
recency_factor = max(0.5, 1.0 − days_since_last_violation × 0.1)


Effective score for gating = `(network_score × network_weight) + (local_score × (1 − network_weight))`, where each merchant configures how much it trusts the network vs. its own history with that agent. Every score is returned with a human-readable breakdown trace — never a bare number.

**Payment** (`payments/razorpay_client.py`) — Razorpay Payment Links, test mode. Scoped single-use transaction tokens (inspired by OpenAI/Stripe ACP) prevent replay while preserving idempotency for legitimate retries.

**Audit Chain** (`audit/logger.py`) — every event SHA-256 hash-chained to the previous entry; tampering is independently detectable via `/admin/verify-audit-integrity`. Customer PII is stored separately from what's hashed (hash commitment / crypto-shredding), so it can be deleted on request (DPDP-aligned) without invalidating the chain's integrity.

**Agentic Directory** (`GET /directory/agent/{id}`) — pre-transaction lookup of an agent's standing, inspired by Visa's Agentic Directory concept.

## Security Boundaries

- Tenant isolation: every `/chat` call requires a per-merchant key, hashed and verified before any logic runs.
- No secret ever has a code-level fallback — the server refuses to boot if `ADMIN_TOKEN`, `MANDATE_SECRET_KEY`, or `RAZORPAY_WEBHOOK_SECRET` are missing or match a known placeholder.
- Webhook signatures are HMAC-verified before any event is trusted.
- Rate limiting on both `/chat` (per-session and per-IP) and admin endpoints.
- Prompt injection attempts are flagged and logged — but the actual safety guarantee is downstream: deterministic validation and gating never trust LLM output, injected or not.

## Data Model (SQLite, WAL mode)

`merchant_config` · `agent_passport` (network) · `agent_identities` (local) · `agent_mandates` · `transaction_tokens` · `pending_approvals` · `logs` (hash-chained audit) · `chat_history`

## Deliberately Not Adopted

**ERC-8004 / x402** (blockchain-based agent identity) — Razorpay's rails are UPI/NPCI-based, not blockchain. Adopting a blockchain identity layer here would be a domain mismatch, not a strength — noted explicitly rather than silently avoided.

## Production Gaps

See "Known Limitations" in [README.md](README.md) for the honest list — database, auth, agent identity, observability, and PII handling all have named, specific production-readiness gaps rather than an implied "this is finished."

## 8. Failure Modes

### Gemini Safety Fallback and Timeouts
During normal operation, if a live Gemini call exceeds the configured 180-second timeout—whether due to network latency or silent internal safety fallbacks triggered by edge-case prompts—the system will not hang indefinitely. Instead, the `process_request` logic catches the exception and returns a safe, hardcoded fallback response (an empty cart with a polite apology). This ensures the application remains responsive and the transaction gracefully fails closed, rather than deadlocking the user's session or the API gateway.
