# Ambit: Trust Infrastructure for Agentic Commerce

Ambit is a bounded agentic checkout system that enforces immutable business rules, deterministic trust scoring, and transparent gating over autonomous B2B AI agents, complementing existing payment rails to make agent-led transactions safe and compliant.

---

## The Problem
As AI agents move from chat interfaces to autonomous actors capable of spending money (Agentic Commerce), merchants face a severe trust gap. Current LLMs are non-deterministic, prone to hallucination, and vulnerable to prompt injection. Letting an AI directly interface with a payment gateway to build carts or execute transactions creates unbounded financial and reputational risk.

## The Solution
Ambit acts as an **immutable policy and trust layer** sitting *between* the AI agent and the payment gateway. 

Rather than trying to force the LLM to behave perfectly, Ambit assumes the LLM is adversarial. It intercepts the agent's proposed cart and intent, validates it against a strict server-side catalog, checks for semantic "intent drift", applies cryptographic mandate limits, and maintains a portable Trust Ledger. If the agent violates any policy, Ambit deterministically blocks the transaction or routes it to a human manager for approval.

## Why Now
Agentic commerce is the next frontier of B2B SaaS. However, enterprise adoption is entirely blocked by safety concerns. Ambit provides the necessary "brakes" (guardrails and accountability) so that businesses can confidently deploy the "engine" (autonomous agents).

---

## Architecture

Ambit uses a multi-stage deterministic pipeline. The LLM simply proposes a cart; the code decides if it can be purchased.

```mermaid
graph TD
    User(("Human / AI Buyer")) --> Agent["Agent Core (LLM + RAG)"]
    Agent -- Proposes Intent + Cart --> Mandate["Mandate Verification"]
    
    subgraph Ambit Deterministic Gating Layer
        Mandate --> Catalog["Server-Side Catalog Validation"]
        Catalog --> Drift["Intent Drift Check"]
        Drift --> Risk["Risk Engine"]
        Risk -- LOW / MED / HIGH / CRITICAL --> Gate{"Gating Decision"}
    end
    
    Gate -- Block --> Audit["Audit Chain"]
    Gate -- Pending --> Queue["Admin Queue / UPI Circle"]
    Gate -- Approve --> Payment["Payment Gateway"]
    
    Queue -- Approve/Reject --> Payment
    Payment --> Audit
    Audit -- Feedback Loop --> Trust[("Trust Ledger Update")]
    Trust -. Influences .-> Risk

    style Agent fill:#e2e8f0,stroke:#64748b
    style Gate fill:#fef08a,stroke:#ca8a04
    style Trust fill:#d8b4fe,stroke:#9333ea
    style Audit fill:#bbf7d0,stroke:#16a34a
    style Risk fill:#fca5a5,stroke:#dc2626
```

---

## Demo & Usage

### 1. Start the API Server
Ensure your environment is configured (see [Known Limitations](#known-limitations) for required secrets).
```bash
python main.py
```
*(Runs on port 8000. Provides the `/chat`, `/admin`, and `/webhook` endpoints.)*

### 2. Start the Merchant Dashboard
```bash
streamlit run dashboard/app.py
```
*(Provides the 3-View Interface: Buyer, Merchant, and Agent Passport)*

### Key Workflows
- **The Honest Upsell (Passed)**: A buyer asks for a POS device. The agent recommends adding a payroll subscription. Because the agent is in `upsell` mode, Ambit approves the core item and permits the upsell, sending a payment link immediately.
- **The Hallucination (Blocked)**: The agent tries to add a nonexistent SKU or modify a price. Ambit catches this via the server-side catalog check and deterministically blocks it.
- **The High-Value Order (Pending)**: An order exceeds the `spend_cap_ceiling_inr`. Ambit routes the cart to the Merchant Dashboard's Pending Approvals queue for human sign-off before generating a payment link.

---

## Evaluation & Metrics

Ambit relies on rigorous, offline verification rather than anecdotal testing.

### 1. Deterministic Robustness (Offline Harness)
We evaluate Ambit's gating layer against 20 adversarial payloads (including price spoofing, inventory exhaustion, and prompt injections) independently of LLM generation. 
- **Score:** 1.00 Macro F1 (20/20 scenarios passed).
- **Tool:** `python eval/offline_eval.py`

### 2. Synthetic Growth Metrics
To evaluate the commercial impact of agentic upsells, we use a **Synthetic Controlled Experiment**. 
*Note: This is a directional prototype result using synthetic sessions. It is not evidence of production causal uplift or statistical significance.*
- **Methodology:** Parallel A2A (Agent-to-Agent) simulations tracking Baseline vs. Upsell constraints.
- **Tool:** `python growth_metrics.py` (Outputs to `growth_metrics_report.json`).

---

## Security & Positioning

### Razorpay Positioning
**Razorpay provides the payment rails; Ambit provides the trust layer.**
Ambit is an experimental policy layer designed to complement existing payment infrastructure. It is not a replacement for Razorpay, nor does it imply Razorpay lacks agentic capabilities. As the industry moves toward agentic commerce (with Visa, Mastercard, Stripe, and OpenAI building in this space), Ambit demonstrates the necessary gating infrastructure that makes autonomous payments safe.

### Known Limitations (Production-Readiness Review)
Ambit is a functional prototype. Before production deployment, the following must be addressed:
- **Authentication**: Currently uses static `ADMIN_TOKEN`. Production requires OAuth 2.0 / OIDC.
- **Tenant Isolation**: Uses environment variables (`MERCHANT_A_KEY`). Production requires a dedicated KMS and strict database row-level security.
- **Database**: Uses SQLite with WAL. Production requires a robust RDBMS like PostgreSQL for concurrency and scaling.
- **Agent Identity**: Currently uses string abstractions (`agent_id`). Production requires real cryptographic signing (e.g., JWT/mTLS) from the agent's origin.
- **Concurrency**: `time.time()` latency tracking is naive. Production requires OpenTelemetry tracing.
- **PII Scope**: Audit logs currently store raw chat payloads. Production requires PII scrubbing before database insertion.

---

## Future Work
- **Global Standards Alignment**: Further integration with emerging autonomous payment standards (e.g., OAuth for Agents).
- **Semantic Risk Scoring**: Adding a secondary ML layer to detect highly sophisticated contextual prompt injections that evade structural checks.
