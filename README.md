# Ambit — Agentic Procurement & Trust Ledger

Ambit is a next-generation agentic checkout and trust management system designed to secure AI-to-AI and AI-to-Human commerce. It sits exactly at the intersection of AI procurement agents and merchant payment gateways, ensuring that autonomous buyers operate within cryptographically enforced boundaries.

![Architecture Diagram](architecture_diagram.svg)

## 🚀 Core Features

1. **Agent Passport & Trust Ledger:**
   Unlike traditional fraud models, Ambit uses a **deterministic mathematical ledger**. Agents build a "Trust Score" across the network based on successful clean transactions versus blocked/flagged anomalies. This score dictates real-time spend ceilings and dynamic escalation boundaries.

2. **Cryptographic Mandates (Zero-Trust Gating):**
   Ambit implements strict single-use transaction tokens and cryptographic mandates. Merchant admins can explicitly authorize an autonomous agent with a signed JSON payload, establishing absolute limits on spend amount and category that the AI agent physically cannot bypass.

3. **Human-in-the-Loop Escalation:**
   If a transaction exceeds the AI's auto-approve boundaries but is within escalation limits, the cart is held in a `PENDING_APPROVAL` state. The Trust Ledger reconciles changes *only* after a human administrator explicitly approves or blocks the transaction.

## 📊 System Evaluation & Metrics

Ambit is built for production rigor. We enforce strict Retrieval-Augmented Generation (RAG) limits to ensure accurate product matching, and we track the financial performance of baseline agents versus active upsell agents.

### RAG Retrieval Accuracy
- **Mean Precision:** 0.66
- **Mean Recall:** 0.98 
*(Evaluated across 10 catalog items with strict k=2 retrieval boundaries)*

### Simulated Agent Growth Metrics (5-Batch Variance)
- **Baseline Agent:** Avg Cart Value: ₹4,166.67 (Var: 3.47e7) | Attach Rate: 0.0%
- **Upsell Agent:** Avg Cart Value: ₹2,500.00 (Var: 1.38e7) | Attach Rate: 0.0%

*(Note: Data reflects deterministic simulation behavior without human intervention).*

## 🛡️ Security Hardening

Ambit implements production-grade security:
- **Hard-fail Startup Checks:** The system will physically refuse to boot if `ADMIN_TOKEN`, `MANDATE_SECRET_KEY`, or `RAZORPAY_WEBHOOK_SECRET` are missing or match default placeholders.
- **Idempotency Locks:** Webhooks enforce strict idempotency logic to prevent duplicate payment link generation from network retries.

## ⚙️ Quick Start

### 1. Environment Setup
```bash
cp .env.example .env
# Fill in your GEMINI_API_KEY, RAZORPAY_KEY_ID, and RAZORPAY_KEY_SECRET
# Do NOT use default placeholders for ADMIN_TOKEN or MANDATE_SECRET_KEY!
```

### 2. Install Dependencies
```bash
python -m venv venv
source venv/bin/activate  # Or `venv\Scripts\activate` on Windows
pip install -r requirements.txt
```

### 3. Run the Services
**Start the API Backend:**
```bash
python -m uvicorn main:app --reload
```

**Start the Admin Dashboard:**
```bash
streamlit run dashboard/app.py
```

### 4. Run the Test Suite
```bash
python -m pytest tests/
```
