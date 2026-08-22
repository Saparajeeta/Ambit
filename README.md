# Ambit: Bounded Agentic Checkout System

Ambit is an experimental bounded agentic checkout system designed to demonstrate safe, agent-driven commerce. 

It embodies a core principle for AI in fintech: **AI proposes, Code disposes.** A conversational AI agent (powered by Gemini) acts as a B2B sales assistant, helping merchants explore and purchase Razorpay products (like Smart POS devices, RazorpayX Payroll, or Magic Checkout) using natural language. However, the agent has *no direct authority to execute a transaction*. Every proposed cart is intercepted by a strict, hard-coded **Gating Layer** that enforces immutable business rules (such as spend caps and hardware limits). Only if the gating layer approves the cart does the system proceed to create an order via the Razorpay API. Every decision, whether approved or blocked, is logged to an immutable audit trail.

## Architecture

1. **User Input:** Natural language query sent to the FastAPI backend.
2. **AI Agent (`agent/agent.py`):** Gemini reads the Razorpay product catalog (`catalog.json`), recommends relevant B2B solutions, explains its reasoning, and builds a list of SKUs.
3. **Gating Layer (`gating/limits.py`):** The proposed cart is validated against strict rules (e.g., maximum ₹50,000 total spend, max 2 hardware items). The LLM is *never* trusted to enforce these limits on its own.
4. **Payment Layer (`payments/razorpay_client.py`):** If gating passes, a test order is created via the Razorpay Orders API.
5. **Audit Logger (`audit/logger.py`):** Every step (Agent reasoning, Gating result, Payment result) is written to a local SQLite database (`audit_logs.db`).
6. **Dashboard (`dashboard/app.py`):** A Streamlit app reads the SQLite DB to provide a real-time, explainable view of the agent's behavior and the gating layer's interventions.

## Setup Instructions

1. **Install Dependencies:**
   ```bash
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Environment Variables:**
   Copy `.env.example` to `.env` and fill in your keys:
   - `RAZORPAY_KEY_ID`: Your Razorpay Test Key ID
   - `RAZORPAY_KEY_SECRET`: Your Razorpay Test Key Secret
   - `GEMINI_API_KEY`: Your Google Gemini API Key

3. **Run the Backend API:**
   Ensure your virtual environment is active, then run:
   ```bash
   uvicorn main:app --reload
   ```
   The API will automatically redirect to the interactive Swagger UI at `http://localhost:8000/docs`.

4. **Run the Audit Dashboard:**
   In a separate terminal (with the virtual environment active), run:
   ```bash
   streamlit run dashboard/app.py
   ```
   The dashboard will be available at `http://localhost:8501`.

## How to Test

1. Open `http://localhost:8000/docs` and try the `/chat` endpoint.
2. **Success Case:** Send a query like: *"I want to buy a Smart POS device and a Soundbox for my store."* (Under ₹50,000 limit).
   - Expected: Agent recommends the items, Gating approves it, Razorpay creates an order.
3. **Rejection Case:** Send a query like: *"I want to buy a Smart POS, the Subscriptions Engine, and Payroll Pro."* (Over the ₹50,000 spend cap).
   - Expected: Agent builds the cart. Gating layer intercepts and **blocks** the transaction. Razorpay is not called.
4. Open the Streamlit dashboard to see the audit trail of both attempts, clearly showing why the agent was blocked by the code layer.

## Compliance & Data Handling

### DPDP-Aligned Right to Erasure
Ambit supports data subject rights (e.g., India's Digital Personal Data Protection Act) via a dedicated `/admin/purge-customer-data` endpoint. 
When invoked, Ambit deletes the raw PII from the database. However, to maintain the integrity of the tamper-evident audit log, Ambit uses **Hash Commitment** (Crypto-Shredding). The PII is hashed separately, and the hash is committed to the main chain. When the PII is purged, the chain remains mathematically verifiable, proving that specific PII existed without retaining the raw data.

### PCI DSS Architecture
Ambit never stores, transmits, or processes raw card or UPI credentials. All payment collection happens strictly on Razorpay's own PCI DSS Level 1 certified hosted checkout via Payment Links. This is a deliberate architectural decision to ensure the agent layer remains completely out of scope for PCI compliance.

## Razorpay Ecosystem Alignment: Ambit & UPI Reserve Pay

Ambit's gating layer is a complementary, application-level safety layer. It decides whether a specific AI agent's proposed cart should be allowed to reach payment at all, enforcing per-merchant business rules (category limits, spend tiers, escalation workflows) that sit above and alongside payment-rail mechanisms like **UPI Reserve Pay**.

While UPI Reserve Pay governs the consent-based, pre-authorized payment execution itself, Ambit governs the agent's boundaries *before* execution. In a production deployment, Ambit's approved carts would settle directly through Reserve Pay's pre-authorization rather than a manually-clicked Payment Link. 

*Note: This project uses Payment Links in test mode as the closest available simulation of that settlement step, since direct UPI Reserve Pay rail integration requires production-level NPCI access not available in a hackathon test environment.*

## Intellectual Property & Licensing

This repository utilizes a dual configuration architecture to protect the proprietary nature of its intelligent agent behavior.
- **`config/tuned_params.py`** contains the true, tuned system instructions, prompt designs, and gating thresholds that power Ambit. This file is strictly excluded from version control (`.gitignore`).
- **`config/tuned_params.example.py`** provides a structural skeleton so that the application can be safely run and reviewed without exposing trade secrets.
- **LICENSE**: This software is provided under an "All Rights Reserved" copyright for evaluation purposes only. Please see the `LICENSE` file for exact terms.
