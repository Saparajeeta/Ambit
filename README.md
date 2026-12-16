<div align="center">

# Ambit

### The trust, policy and liability layer for AI agents that spend money

*The agent proposes. Code disposes. The buyer consents. A receipt proves it.*

[![Tests](https://github.com/Saparajeeta/Ambit/actions/workflows/test.yml/badge.svg)](https://github.com/Saparajeeta/Ambit/actions/workflows/test.yml)
![Python](https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Razorpay](https://img.shields.io/badge/Razorpay-test%20mode-0C2451?logo=razorpay&logoColor=white)
![Built for](https://img.shields.io/badge/Razorpay%20AI%20Buildathon-2026-3395FF)

<img src="docs/dashboard-tour.gif" alt="Ambit dashboard tour" width="880">

</div>

---

## The problem

AI agents are starting to **buy things for people**. Razorpay and NPCI already run live pilots where a chatbot completes a purchase using UPI Reserve Pay. That solves *whether a payment can happen*. Three questions are still unanswered:

| | Today | Real-world consequence |
|---|---|---|
| **Who is this agent?** | Whoever holds the API key *is* the agent. | A leaked key or a spoofed `agent_id` spends freely. |
| **Should this purchase happen?** | The bank checks a limit; nobody checks *intent*. | An agent splits one big buy into small ones, or buys something the human never asked for. |
| **Who is liable when it goes wrong?** | Evidence is scattered across chat logs. | A disputed agent purchase is hard to contest. |

## What Ambit does

Ambit sits **between the AI agent and the payment**. It treats the LLM as untrusted and makes every money decision in plain, auditable code.

```mermaid
flowchart LR
    A(["AI buying agent<br/>LLM + RAG"]) -- "signed request<br/>(Ed25519)" --> I

    subgraph AMBIT ["Ambit control plane"]
        direction TB
        I["1 Identity<br/>key, nonce, kill switch"] --> V["2 Validate<br/>real SKU, price, stock"]
        V --> M["3 Mandate<br/>scope, budget, buyer's own rules"]
        M --> R["4 Risk and intent<br/>trust score, cart-splitting guard"]
        R --> D{"Decision"}
    end

    D -- approve --> P["Razorpay order<br/>+ signed receipt"]
    D -- "needs the human" --> B(["Buyer approves<br/>with a one-time code"])
    B --> P
    D -- block --> X["Nothing is created<br/>reason is logged"]

    P --> W["Webhooks<br/>deduplicated, any order"]
    W --> O["Order ledger<br/>+ reconciliation"]
    W --> DS["Dispute"]
    DS --> E["Sealed evidence pack<br/>agent key, mandate, consent, receipt"]
    DS --> T["Trust score drops<br/>agent auto-suspended"]
    T -. feeds back .-> R
```

## Value for every party

| Who | What they get |
|---|---|
| **The buyer** | Their *own* limits (daily cap, hours, orders per day), approval with a one-time code on big purchases that **the merchant cannot override**, and a **freeze-everything** button. |
| **The network / issuer** | A **signed, offline-verifiable receipt** for every order. It binds the agent key, the mandate, the exact cart and the decision. Public key at `/.well-known/jwks.json`. |
| **The merchant / PSP** | Reconciliation that **finds and heals missed webhooks**, per-agent scorecards, signed outbound webhooks, a **circuit breaker** that suspends a bad agent, and **sealed dispute evidence** with a CONTEST / ACCEPT recommendation. |

<details>
<summary><b>What is enforced, in code, with no LLM involved</b></summary>

| Risk | Control |
|---|---|
| Spoofed or replayed agent | Ed25519 signed requests: body hash + nonce + timestamp, replay-protected |
| Overspending / cart-splitting | Mandate budget ledger (reserve, settle, release) + cumulative guard per agent identity |
| Misbehaving agent | Kill switch (ACTIVE / SUSPENDED / REVOKED), mandate revoke, automatic suspension after lost disputes |
| Duplicate / out-of-order webhooks | Idempotent, monotonic order state machine |
| Razorpay outage | Fail-closed. Never a fake success. Simulation only when explicitly enabled and labelled |
| Disputes | Dispute outcome feeds the trust score; sealed, tamper-evident evidence pack |
| Tampering | Hash-chained audit log; PII erasable without breaking the chain |

</details>

## See it in action

<table>
<tr>
<td width="50%"><img src="docs/screenshots/commerce.png" alt="Commerce: an agent proposes a cart and every check is shown"><br><sub><b>Commerce</b>: the agent proposes, every check is shown before a decision.</sub></td>
<td width="50%"><img src="docs/screenshots/buyer_app.png" alt="Buyer App"><br><sub><b>Buyer App</b>: the human's limits, approvals and panic button.</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/buyer_frozen.png" alt="All agent spending frozen"><br><sub><b>Freeze</b>: one click stops every agent acting for the buyer.</sub></td>
<td width="50%"><img src="docs/screenshots/insights.png" alt="Insights"><br><sub><b>Insights</b>: agent GMV, approval rate, value of blocked carts.</sub></td>
</tr>
</table>

<details>
<summary><b>Watch the 9-step terminal demo</b> (identity → attacks → step-up → freeze → reconciliation → dispute → circuit breaker)</summary>
<br>
<img src="docs/demo.gif" alt="Terminal demo" width="880">
<br><sub>Real output of <code>python demo_agent_lifecycle.py</code>. It needs no keys and no network.</sub>
</details>

## One purchase, end to end

```mermaid
sequenceDiagram
    autonumber
    participant Agent
    participant Ambit
    participant Buyer
    participant Razorpay
    Agent->>Ambit: signed cart proposal (₹12,500)
    Ambit->>Ambit: identity, mandate, intent and risk checks pass
    Ambit-->>Buyer: above your ₹5,000 limit: approve? (one-time code)
    Buyer->>Ambit: code (10 min, 3 tries)
    Ambit->>Razorpay: create order
    Ambit-->>Agent: order + signed receipt
    Razorpay-->>Ambit: payment.captured webhook
    Razorpay-->>Ambit: payment.dispute.created (weeks later)
    Ambit->>Ambit: seal evidence: agent key, mandate, buyer consent, receipt
```

## Results

| | |
|---|---|
| Automated tests | **148** passing (identity, lifecycle, buyer controls, receipts, reconciliation, MCP), run in CI on every push |
| Gating robustness (offline, 20 scenarios) | **Macro F1 1.00** |
| Retrieval (34 ground-truth queries) | Precision **66%**, Recall **98%** |
| Trust score separation (synthetic good vs risky agents) | **48 points**, no overlap |
| Cart-splitting | Found by our own red-team run, **fixed**, and documented in [EVALUATION.md](EVALUATION.md) |

Every number comes from a script in this repo. Two evaluations are marked *pending re-verification* in [EVALUATION.md](EVALUATION.md) rather than hidden.

## Run it

```bash
git clone https://github.com/Saparajeeta/Ambit.git && cd Ambit
python -m venv venv && source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

python demo_agent_lifecycle.py        # 60-second tour. No keys, no network, no server.
python -m pytest tests -q             # 148 tests
```

Full app (simulation mode needs no Razorpay account):

```bash
cp .env.example .env                  # set ADMIN_TOKEN, MANDATE_SECRET_KEY, RAZORPAY_WEBHOOK_SECRET; AMBIT_SIMULATE_PAYMENTS=true
python main.py                        # API on :8000
streamlit run dashboard/app.py        # dashboard on :8501 (8 pages)
```

Agents can also connect through **Ambit Guard**, an MCP server (`python mcp_server.py`), instead of being handed raw Razorpay tools. API and config reference: [docs/API.md](docs/API.md).

## Project map

```
main.py                  FastAPI app: /chat, webhooks, admin
checkout/service.py      THE pipeline. /chat, approvals and MCP all go through it
identity/                agent keys, signed mandates, budget ledger, buyer policy
principals/              buyers: token, freeze, one-time-code approvals
gating/  trust/          deterministic risk + intent checks, portable trust score
payments/                Razorpay client, webhook state machine, reconciliation
attestation/             signed receipts + public key
disputes/  insights/     evidence packs, merchant scorecards
notifications/           buyer feed, signed merchant webhooks with retry
mcp_server.py            "Ambit Guard" MCP server
dashboard/app.py         Streamlit dashboard
tests/  eval/            148 tests, offline evaluation harness
```

Design details: [ARCHITECTURE.md](ARCHITECTURE.md).

## Honest limits

Ambit is a hackathon prototype, and this section says so on purpose:

- **Simulation by default.** Payments run against Razorpay *test mode* or a labelled simulation. Disputes are exercised with signed webhook fixtures, not live ones.
- **SQLite and a static admin token.** Production needs Postgres, proper auth (OIDC) and a KMS.
- **No real SMS or push.** The one-time code appears in the in-app feed only when `AMBIT_SIMULATE_NOTIFICATIONS=true`.
- **Receipts use Ambit's own format**, inspired by AP2 and card-network agent programs. It is not an adopted standard, and the Mastercard / Slice-style ideas are *design analogies*, not integrations.
- Rate limits are per-process, and signing keys have no rotation yet.
- **Not production-ready.** No TLS, backups, monitoring, staging or legal text. The full 49-item audit, with evidence, is in [`docs/PRODUCTION_READINESS.md`](docs/PRODUCTION_READINESS.md).

## Positioning

Razorpay provides the payment rails. Ambit is the policy and trust layer that could sit beside them: it does not replace Razorpay, and it does not claim Razorpay lacks agentic features. Global players (Visa, Mastercard, Google AP2, OpenAI/Stripe ACP) are building comparable layers. Ambit shows what that could look like on UPI rails, today.

---

<div align="center">
<sub>Built for the <b>Razorpay AI Buildathon 2026</b> · Track: AI Growth & Agentic Commerce · <a href="EVALUATION.md">Evaluation</a> · <a href="ARCHITECTURE.md">Architecture</a> · <a href="docs/API.md">API</a></sub>
</div>
