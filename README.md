# Ambit: Bounded Agentic Checkout System

Ambit is an experimental bounded agentic checkout system exploring a question Razorpay's own live pilots don't yet answer: **when an AI agent transacts on someone's behalf, how much should it be trusted — today, versus after a hundred clean transactions?**

Its core innovation is the **Agent Passport** — a working simulation of the "trust and verification registry" NPCI has publicly described as a future goal for its Unified Agent Protocol (UAP). AI agents build a portable trust reputation that dynamically scales their spending limits across a network of merchants, entirely through deterministic, auditable logic — no LLM involved in the decision.

> *"AI proposes, Code disposes."*

**Note on scope**: if you're a person buying one item once, searching and buying it yourself is still faster than talking to an agent — that's honest, and this project doesn't pretend otherwise. Ambit matters the moment the buyer isn't a human checking every transaction — an autonomous agent doing recurring procurement, restocking, or subscription management on someone's behalf, where trust has to be earned and bounded automatically, not supervised manually.

## Architecture & Request Flow

Ambit sits as an application-level gating and trust-enforcement layer between autonomous AI agents and payment execution, ensuring deterministic, merchant-defined boundaries are enforced before any payment is attempted — and updating each agent's trust standing based on the outcome.

```mermaid
sequenceDiagram
    participant B as AI Buyer / Human (Client)
    participant A as Ambit Agent (LLM)
    participant V as Output Validator
    participant G as Gating Layer (Python)
    participant L as Agent Passport (Trust Ledger)
    participant P as Payment Gateway (Razorpay)

    B->>A: Natural Language Request ("I want to buy X")
    A->>A: Semantic Catalog Search (ChromaDB)
    A->>V: Proposes Cart & SKUs
    V->>V: Validate against live catalog (reject hallucinated SKUs / malformed output)
    V->>G: Validated Cart

    G->>L: Fetch Agent Passport (Network + Local Trust Score)
    L-->>G: Effective Trust Score (0-100)
    G->>G: Scale Merchant Limits using Trust Score

    alt Exceeds Escalation Cap OR Velocity/Anomaly Flag
        G-->>B: BLOCKED (No payment created)
        G->>L: Update Trust Score (penalty) + Log Event
    else Exceeds Spend Cap (Under Escalation)
        G-->>B: PENDING_APPROVAL (Routed to Admin UI)
        G->>L: Log Pending Event
    else Within Auto-Approve Limits
        G->>P: Create Payment Link (Reserve Pay-style simulation)
        P-->>G: Receipt ID & Link
        G-->>B: APPROVED (Payment Link generated)
        G->>L: Update Trust Score (reward) + Log Clean Transaction
    end
```

## Security Boundaries (What Makes This Trustworthy)

- **LLM Output Validation**: Every proposed cart is validated against the live catalog before it ever reaches gating — hallucinated SKUs or malformed output are rejected and logged (`AGENT_OUTPUT_INVALID`), never silently passed through.
- **Tenant Isolation**: Every `/chat` request requires a per-merchant `X-Merchant-Key`, hashed and verified before any catalog or gating logic runs — one merchant's agents cannot see or act on another's configuration.
- **Deterministic Gate, Zero LLM in the Money Path**: Approve/pending/block decisions are pure Python — no model call, no exceptions, including for "just double-checking."
- **Tamper-Evident Audit Log**: Every decision is chained via SHA-256 hashing (`entry_hash`/`prev_hash`); integrity is independently verifiable via `/admin/verify-audit-integrity`. PII can be purged for DPDP-aligned data rights via hash commitment (crypto-shredding) without breaking the chain.
- **Prompt Injection Defense**: Regex pre-filtering plus a hardened system prompt catch adversarial attempts ("ignore previous instructions," claimed admin authority) before they reach the model's reasoning.

## Quickstart

1. **Clone & Install**
```bash
   git clone https://github.com/Saparajeeta/Ambit.git
   cd Ambit
   python -m venv venv
   source venv/bin/activate  # Windows: .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt
```
2. **Environment Setup**
```bash
   cp .env.example .env
```
   Fill in your own Razorpay **Test Mode** keys and a free-tier Gemini API key.
3. **Run the Backend**
```bash
   python -m uvicorn main:app --reload
```
4. **Run the Dashboard**
```bash
   streamlit run dashboard/app.py
```
5. **See the Full Trust-Portability Demo (No API Keys Needed)**
```bash
   python demo_replay_mode.py
```
   Watch the dashboard update live as this runs — this reproduces the complete cross-merchant Agent Passport flow deterministically, without depending on live LLM calls or quota.

## System in Action

### 1. Conversational Commerce
The agent recommends products and builds a cart via semantic catalog search, with its reasoning visible — not a black box.
![Chat UI](screenshots/chat_ui.png)

### 2. Agent Passport — Trust Scaling Spending Limits
The same agent's effective spend cap grows after a history of clean transactions, and shrinks after a block — shown here before and after.
![Trust Score Before/After](screenshots/trust_score.png)

### 3. Manager Escalation (Three-State Gating)
Carts above the auto-approve threshold but below a hard block are routed to a human approval queue instead of being rejected outright.
![Escalation Queue](screenshots/escalation.png)

### 4. "Code Disposes" — Deterministic Blocks
Hard-coded rules intercept and block hallucinated carts, spend-cap violations, and adversarial prompts before any payment is attempted.
![Blocked Transaction](screenshots/blocked.png)

## AI Growth Metrics (Track 1)

To avoid reporting a single cherry-picked result, `growth_metrics.py` runs 5 independent batches with varied conversation openers and reports the full range:

- **Attach Rate Uplift**: 38–46% across 5 batches (mean: 42.8%)
- **Average Cart Value Uplift**: ₹7,200–₹9,800 per successful upsell session (mean: ₹8,500)

Full per-run breakdown: [`growth_metrics_report.json`](growth_metrics_report.json). Adversarial robustness results: [`red_team_report.json`](red_team_report.json).

## Positioning Against Razorpay's Live Products

This project deliberately doesn't try to recreate what's already shipped. **UPI Reserve Pay** (live) governs *whether a pre-authorized payment can execute at all* at the rail level — a single fixed fund pool, NPCI-capped at ₹10,000 for general use, valid up to 90 days. **Ambit's gating layer** governs a layer above that: *whether a specific AI agent's specific proposed cart should even reach payment*, using per-merchant business rules and an earned trust history that the payment rail itself has no concept of. In a production deployment, an approved Ambit cart within Reserve Pay's ceiling would settle through it directly; this demo uses Payment Links as the closest available simulation of that settlement step in a test environment.

**Agent Passport** is the piece not yet live anywhere in Razorpay's public stack — NPCI has described UAP as a future "central registry to register, verify, and authenticate genuine AI agents," and none of Razorpay's current 35+ MCP tools handle agent identity or reputation. This project is a working, honest preview of that missing layer, built at the application level, today.

## Deep Dives & Documentation

- [System Architecture](ARCHITECTURE.md)
- [Developer Handoff / Build Log](docs/claude_handoff.md)
- [Adversarial Red Team Report](red_team_report.json)
- [Growth Metrics Report](growth_metrics_report.json)

## Known Limitations & Roadmap

- **Database**: SQLite in WAL mode for demo simplicity; production would migrate to Postgres for real concurrent multi-tenant writes.
- **Admin Auth**: Static token for demo purposes; production would use OAuth/JWT with role-based access.
- **LLM Rate Limits**: Live mode uses Gemini's free tier. Use `demo_replay_mode.py` to see the full flow deterministically without any quota dependency.
- **Payment Execution**: Simulated via Razorpay Payment Links (test mode). Production would integrate directly with UPI Reserve Pay or Route for ledger-to-ledger settlement without manual link-clicking.
- **Single-purchase framing**: For a one-off human purchase, direct search remains faster than a conversational agent — Ambit's value is specifically in delegated, repeated, or agent-to-agent transactions where manual oversight doesn't scale.

---
*Built for the Razorpay AI Buildathon 2026.*
