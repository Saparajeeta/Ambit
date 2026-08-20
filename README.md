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
