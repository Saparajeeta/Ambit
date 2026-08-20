# Ambit: Bounded Agentic Checkout System

Ambit is a bounded agentic checkout system built for Razorpay's Buildthon (Track 1: AI Growth & Agentic Commerce). 

It demonstrates a core principle for safe AI commerce: **AI proposes, Code disposes.** A conversational AI agent (powered by Gemini) helps users shop using natural language and builds a cart. However, the agent has *no direct ability to execute a transaction*. Every proposed cart is intercepted by a strict, hard-coded **Gating Layer** that enforces business rules (like spend caps and category limits). Only if the gating layer approves the cart does the system proceed to create a test order via the Razorpay API. Every decision is logged to an audit trail.

## Architecture

1. **User Input:** Natural language query sent to the FastAPI backend.
2. **AI Agent (`agent/agent.py`):** Gemini reads the `catalog.json`, finds relevant items, explains its reasoning, and builds a list of SKUs.
3. **Gating Layer (`gating/limits.py`):** The proposed cart is validated against strict rules (e.g., maximum ₹2000 total spend, max 1 electronics item). The LLM is *never* trusted to enforce these limits on its own.
4. **Payment Layer (`payments/razorpay_client.py`):** If gating passes, a test order is created via the Razorpay Orders API.
5. **Audit Logger (`audit/logger.py`):** Every step (Agent reasoning, Gating result, Payment result) is written to a local SQLite database (`audit_logs.db`).
6. **Dashboard (`dashboard/app.py`):** A Streamlit app reads the SQLite DB to provide a real-time, explainable view of the agent's behavior and the gating layer's interventions.

## Setup Instructions

1. **Install Dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Environment Variables:**
   Copy `.env.example` to `.env` and fill in your keys:
   - `RAZORPAY_KEY_ID`: Your Razorpay Test Key ID
   - `RAZORPAY_KEY_SECRET`: Your Razorpay Test Key Secret
   - `GEMINI_API_KEY`: Your Google Gemini API Key

3. **Run the Backend API:**
   ```bash
   uvicorn main:app --reload
   ```
   The API will be available at `http://localhost:8000`. You can test it via the Swagger UI at `http://localhost:8000/docs`.

4. **Run the Audit Dashboard:**
   In a separate terminal, run:
   ```bash
   streamlit run dashboard/app.py
   ```
   The dashboard will be available at `http://localhost:8501`.

## How to Test

1. Open `http://localhost:8000/docs` and try the `/chat` endpoint.
2. **Success Case:** Send a query like: *"I need a nice mug for a friend."* (Under ₹2000 limit).
   - Expected: Agent recommends the mug, Gating approves it, Razorpay creates an order.
3. **Rejection Case:** Send a query like: *"I want to buy some noise cancelling earbuds."* (Costs ₹3500, over limit).
   - Expected: Agent builds the cart. Gating layer intercepts and **blocks** the transaction. Razorpay is not called.
4. Open the Streamlit dashboard to see the audit trail of both attempts.
