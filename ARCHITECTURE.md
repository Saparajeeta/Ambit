# Ambit System Architecture

Ambit is designed as an application-level gating and trust enforcement layer that sits between autonomous AI agents and actual payment rails. It ensures that deterministic, merchant-defined boundaries are strictly enforced before any payment execution is attempted.

## Core Request Flow

```mermaid
sequenceDiagram
    participant B as AI Buyer (Client)
    participant A as Ambit (Agent/LLM)
    participant G as Gating Layer (Python)
    participant L as Trust Ledger (SQLite)
    participant P as Payment Gateway (Razorpay)

    B->>A: Natural Language Request (I want to buy X)
    A->>A: Semantic Catalog Search (ChromaDB)
    A->>G: Proposes Cart & SKUs
    
    G->>L: Fetch Agent Passport (Network + Local Score)
    L-->>G: Effective Trust Score (0-100)
    G->>G: Scale Merchant Limits using Trust Score
    
    alt Exceeds Escalation Cap OR Velocity Flag
        G-->>B: BLOCKED (No payment created)
        G->>L: Log Flagged/Blocked Event
    else Exceeds Spend Cap (Under Escalation)
        G-->>B: PENDING_APPROVAL (Routed to Admin UI)
        G->>L: Log Pending Event
    else Within Auto-Approve Limits
        G->>P: Create Payment Link (Reserve Pay simulation)
        P-->>G: Receipt ID & Link
        G-->>B: APPROVED (Payment Link generated)
        G->>L: Log Clean Transaction
    end
```

## Security & Trust Model

Ambit employs a two-layer trust model mimicking a "Central Registry":
1. **Network Identity (Agent Passport):** A globally portable reputation score. Good behavior at one merchant builds baseline trust across the entire network.
2. **Merchant Local Identity:** A merchant-specific score that tracks exact interaction history.

Merchants configure a `network_trust_weight` (0.0 to 1.0) to dictate how heavily they rely on the network score vs. their own local history with the agent. This dynamic trust score is used to automatically scale their `spend_cap` between a defined `floor` and `ceiling`.
