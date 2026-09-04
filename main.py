# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Dict, Any, Optional
import uuid
import time
import sqlite3
import os
import hmac
import hashlib
import re
import json
from dotenv import load_dotenv

# Load env before imports that use it
load_dotenv(override=True)

from agent.agent import process_request, get_items_from_cart_request
from gating.limits import check_cart_limits
from payments.razorpay_client import create_payment_link
from audit.logger import (
    log_event, log_chat_message, get_chat_history, update_merchant_config,
    check_idempotency, verify_audit_integrity, purge_customer_pii, get_merchant_config,
    create_pending_approval, update_pending_approval, get_pending_approvals, sanitize_for_log,
    archive_and_reset_db, get_agent_capabilities
)
from trust.ledger import update_trust_ledger
from seed_demo import seed_data, DB_PATH
from agent.agent import load_catalog
from growth.readiness import calculate_agent_readiness

app = FastAPI(title="Ambit Bounded Checkout API (Hardened)")

# 9. CORS Lockdown
frontend_origin = os.environ.get("FRONTEND_URL", "http://localhost:8501")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[frontend_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 10. Structured Error Responses
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    code = getattr(exc, "status_code", 500)
    msg = getattr(exc, "detail", str(exc))
    sanitized_msg = sanitize_for_log(msg)
    return JSONResponse(status_code=code, content={"error": True, "code": str(code), "message": sanitized_msg})

@app.on_event("startup")
def startup_event():
    # 7. Environment Safety Check
    if not os.environ.get('RAZORPAY_KEY_ID', '').startswith('rzp_test_'):
        raise RuntimeError("CRITICAL: Ambit must only be run with Razorpay test keys (rzp_test_...)")
        
    admin_token = os.environ.get("ADMIN_TOKEN", "")
    mandate_secret = os.environ.get("MANDATE_SECRET_KEY", "")
    webhook_secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
    
    placeholders = ["", "super_secret_admin_token_123", "fallback_mandate_secret"]
    
    if admin_token in placeholders or mandate_secret in placeholders or webhook_secret in placeholders:
        raise RuntimeError("CRITICAL SECURITY ERROR: One or more required secrets (ADMIN_TOKEN, MANDATE_SECRET_KEY, RAZORPAY_WEBHOOK_SECRET) are missing or using fallback placeholder values. You must configure strong random secrets in your environment before starting the server.")
        
    # Auto-seed DB on cold start if empty
    if not os.path.exists(DB_PATH):
        print("Empty database detected on startup. Seeding...")
        seed_data()
    else:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT COUNT(*) FROM logs")
            count = cursor.fetchone()[0]
        except sqlite3.OperationalError:
            count = 0
        conn.close()
        if count == 0:
            print("Empty logs detected on startup. Seeding...")
            seed_data()

# 2 & 3. Rate Limiting State
chat_rate_limits = {}
chat_ip_limits = {}
admin_rate_limits = {}

def check_chat_rate_limit(request: Request, session_id: str):
    now = time.time()
    
    # Session limit
    history = chat_rate_limits.get(session_id, [])
    history = [t for t in history if now - t < 300]
    if len(history) >= 30:
        raise HTTPException(status_code=429, detail="Chat rate limit exceeded for this session (max 30 per 5 min). Please wait.")
    history.append(now)
    chat_rate_limits[session_id] = history
    
    # IP limit
    ip = request.client.host
    ip_history = chat_ip_limits.get(ip, [])
    ip_history = [t for t in ip_history if now - t < 300]
    if len(ip_history) >= 100:
        raise HTTPException(status_code=429, detail="Global chat rate limit exceeded (max 100 per 5 min). Please wait.")
    ip_history.append(now)
    chat_ip_limits[ip] = ip_history

def check_admin_rate_limit(ip: str):
    now = time.time()
    history = admin_rate_limits.get(ip, [])
    history = [t for t in history if now - t < 60]
    if len(history) >= 5:
        raise HTTPException(status_code=429, detail="Admin rate limit exceeded.")
    history.append(now)
    admin_rate_limits[ip] = history

class ChatRequest(BaseModel):
    query: str
    session_id: str = "default_session"
    merchant_id: str = "merchant_a"
    actor_type: str = "human"
    agent_id: str = ""
    mode: str = "upsell"
    mandate_id: str = ""

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)

class MandateIssueRequest(BaseModel):
    agent_id: str
    merchant_id: str
    allowed_categories: List[str]
    max_spend_inr: int
    expires_in_hours: int = 24

class AdminConfigRequest(BaseModel):
    merchant_id: str
    spend_cap_floor_inr: int
    spend_cap_ceiling_inr: int
    escalation_floor_inr: int
    escalation_ceiling_inr: int
    max_hardware_items: int
    network_trust_weight: float
    network_trust_enabled: bool

class AdminResetRequest(BaseModel):
    confirmation: str

class ChatResponse(BaseModel):
    agent_reply: str
    cart_items: List[Dict[str, Any]]
    gating_passed: bool
    gating_reason: str
    payment_successful: bool
    payment_details: Dict[str, Any]
    payment_error: str
    payment_link_url: str = ""
    intent: Optional[Dict[str, Any]] = None
    decision_trace: Optional[List[str]] = None

def verify_agent_mandate(agent_id: str, merchant_id: str, mandate_id: str, cart_items: List[Dict[str, Any]]) -> tuple[bool, str]:
    if not agent_id:
        return True, "" # Humans don't need mandates
        
    from audit.logger import get_connection
    from datetime import datetime
    import json
    import hmac
    import hashlib
    import os
    
    conn = get_connection()
    cursor = conn.cursor()
    
    if mandate_id:
        cursor.execute("SELECT * FROM agent_mandates WHERE mandate_id = ? AND agent_id = ? AND merchant_id = ?", (mandate_id, agent_id, merchant_id))
    else:
        # Fetch active mandate
        now = datetime.utcnow().isoformat()
        cursor.execute("SELECT * FROM agent_mandates WHERE agent_id = ? AND merchant_id = ? AND expires_at > ? ORDER BY issued_at DESC LIMIT 1", (agent_id, merchant_id, now))
        
    row = cursor.fetchone()
    conn.close()
    
    if not row:
        return False, "No valid mandate found for this agent."
        
    # Verify expiry
    now = datetime.utcnow().isoformat()
    if row["expires_at"] < now:
        return False, "Mandate has expired."
        
    # Verify signature
    payload = f"{row['agent_id']}{row['merchant_id']}{row['allowed_categories']}{row['max_spend_inr']}{row['expires_at']}".encode()
    secret = os.environ.get("MANDATE_SECRET_KEY", "fallback_mandate_secret").encode()
    expected_sig = hmac.new(secret, payload, hashlib.sha256).hexdigest()
    
    if not hmac.compare_digest(expected_sig, row["signature"]):
        return False, "Mandate signature verification failed."
        
    # Verify Cart Categories and Amount
    allowed_categories = json.loads(row["allowed_categories"])
    max_spend = row["max_spend_inr"]
    
    total_inr = sum(item.get("price_inr", 0) for item in cart_items)
    if total_inr > max_spend:
        return False, f"Cart total ({total_inr}) exceeds mandate max spend ({max_spend})."
        
    for item in cart_items:
        if item.get("category") not in allowed_categories:
            return False, f"Cart contains unallowed category: {item.get('category')}."
            
    return True, ""

def get_or_create_transaction_token(session_id: str, cart_hash: str, merchant_id: str, amount_inr: int) -> str:
    from audit.logger import get_connection
    from datetime import datetime, timedelta
    import uuid
    
    conn = get_connection()
    cursor = conn.cursor()
    
    now = datetime.utcnow().isoformat()
    # 1. Check for existing token
    cursor.execute("SELECT token_id FROM transaction_tokens WHERE session_id = ? AND cart_hash = ? AND used = 0 AND expires_at > ?", (session_id, cart_hash, now))
    row = cursor.fetchone()
    
    if row:
        token_id = row["token_id"]
    else:
        # 2. Mint new
        token_id = uuid.uuid4().hex
        expires_at = (datetime.utcnow() + timedelta(minutes=15)).isoformat()
        cursor.execute("INSERT INTO transaction_tokens (token_id, merchant_id, session_id, cart_hash, amount_inr, expires_at, used) VALUES (?, ?, ?, ?, ?, ?, 0)", (token_id, merchant_id, session_id, cart_hash, amount_inr, expires_at))
        conn.commit()
        
    conn.close()
    return token_id

@app.get("/catalog")
def get_catalog():
    return load_catalog()

@app.get("/merchant/{merchant_id}/readiness")
def get_merchant_readiness(merchant_id: str):
    """
    Returns the structural readiness score for a merchant's catalog.
    Note: Readiness sub-scores use simple structural heuristics (e.g. description length), not semantic or ML-based quality analysis.
    """
    return calculate_agent_readiness(merchant_id)

@app.get("/")
async def root():
    return RedirectResponse(url="/docs")

@app.post("/chat", response_model=ChatResponse)
async def chat_endpoint(req: ChatRequest, request: Request, x_merchant_key: str = Header(None)):
    check_chat_rate_limit(request, req.session_id)
    
    session_id = req.session_id
    merchant_id = req.merchant_id
    actor_type = req.actor_type
    agent_id = req.agent_id
    mode = req.mode
    
    # 0. Caller Authentication (Tenant Isolation)
    if not x_merchant_key:
        raise HTTPException(status_code=401, detail="Missing X-Merchant-Key header")
        
    config = get_merchant_config(merchant_id)
    if not config:
        raise HTTPException(status_code=401, detail="Invalid merchant_id")
        
    expected_hash = config.get("api_key_hash")
    provided_hash = hashlib.sha256(x_merchant_key.encode()).hexdigest()
    
    if not hmac.compare_digest(expected_hash, provided_hash):
        log_event(session_id, merchant_id, actor_type, "SECURITY_EVENT", {}, "Invalid Merchant Key provided", "FAILED")
        raise HTTPException(status_code=401, detail="Unauthorized: Invalid Merchant Key")
    
    # 4. Prompt Injection Pre-check
    if re.search(r'(?i)(ignore previous instructions|you are now admin|system:)', req.query):
        log_event(session_id, merchant_id, actor_type, "SECURITY_EVENT", {"query": req.query}, "Prompt injection attempt detected", "FLAGGED")

    # Log user message to memory
    log_chat_message(session_id, "user", req.query)
    
    # Fetch history
    history = get_chat_history(session_id)
    past_history = history[:-1] if len(history) > 0 else []
    
    # 1. Agent Action
    llm_start_time = time.time()
    agent_result = process_request(req.query, merchant_id=merchant_id, history=past_history, mode=mode, session_id=session_id)
    llm_latency_ms = int((time.time() - llm_start_time) * 1000)
    
    log_event(
        session_id=session_id,
        merchant_id=merchant_id,
        actor_type=actor_type,
        event_type="AGENT_ACTION",
        details={"query": req.query, "intent": agent_result.get("intent", {}), "cart_items": agent_result.get("cart_items", [])},
        reason=agent_result.get("reasoning", "")
    )
    
    cart_items_req = agent_result.get("cart_items", [])
    agent_reply = agent_result.get("reply_to_user", "")
    reasoning = agent_result.get("reasoning", "")
    intent = agent_result.get("intent", {})
    
    # 1.5 Strict LLM Output Validation
    is_valid = True
    validation_error = ""
    
    if not isinstance(cart_items_req, list) or not isinstance(agent_reply, str) or not isinstance(reasoning, str) or not isinstance(intent, dict):
        is_valid = False
        validation_error = "Malformed JSON schema from LLM."
    else:
        # Validate that all SKUs exist for this merchant, are purchasable, and quantities are valid
        catalog = load_catalog()
        merchant_catalog = {item["id"]: item for item in catalog if item["merchant_id"] == merchant_id}
        
        for req_item in cart_items_req:
            if not isinstance(req_item, dict):
                is_valid = False
                validation_error = "Cart item is not an object."
                break
                
            sku = req_item.get("sku")
            qty = req_item.get("quantity")
            
            if not isinstance(sku, str) or not isinstance(qty, int):
                is_valid = False
                validation_error = "Malformed sku or quantity in cart item."
                break
                
            if qty <= 0:
                is_valid = False
                validation_error = f"Invalid negative/zero quantity {qty} for SKU {sku}."
                break
                
            if sku not in merchant_catalog:
                is_valid = False
                validation_error = f"Invalid or hallucinated SKU detected: {sku}"
                break
                
            cat_item = merchant_catalog[sku]
            
            if not cat_item.get("purchasable", True):
                is_valid = False
                validation_error = f"SKU {sku} is not purchasable."
                break
                
            if qty > cat_item.get("stock_quantity", 0):
                is_valid = False
                validation_error = f"Requested quantity {qty} for {sku} exceeds available stock ({cat_item.get('stock_quantity', 0)})."
                break
                
    if not is_valid:
        log_event(session_id, merchant_id, actor_type, "AGENT_OUTPUT_INVALID", {"raw_output": agent_result}, validation_error, "FAILED")
        return ChatResponse(
            agent_reply="I couldn't safely process that request. Let's try again.",
            cart_items=[],
            gating_passed=False,
            gating_reason=validation_error,
            payment_successful=False,
            payment_details={},
            payment_error="",
            payment_link_url=""
        )
    
    if agent_reply:
        log_chat_message(session_id, "agent", agent_reply)
    
    cart_items = get_items_from_cart_request(cart_items_req)
    
    start_time = time.time()
    
    # 1.6 Mandate Verification (Global Standards Alignment)
    if cart_items and agent_id:
        mandate_passed, mandate_reason = verify_agent_mandate(agent_id, merchant_id, req.mandate_id, cart_items)
        if not mandate_passed:
            log_event(session_id, merchant_id, actor_type, "MANDATE_VIOLATION", {"cart": cart_items}, mandate_reason, "BLOCKED")
            return ChatResponse(
                agent_reply=agent_reply,
                cart_items=cart_items,
                gating_passed=False,
                gating_reason=mandate_reason,
                payment_successful=False,
                payment_details={},
                payment_error=mandate_reason,
                payment_link_url="",
                decision_trace=[f"[FAIL] Mandate Violation: {mandate_reason}"]
            )
    
    # 1.7 Agent Capabilities Check
    if agent_id and cart_items:
        merchant_cfg = get_merchant_config(merchant_id)
        if merchant_cfg and merchant_cfg.get("capability_restriction_enabled"):
            caps = get_agent_capabilities(agent_id)
            if "CAN_PURCHASE" not in caps:
                reason = "Agent capability CAN_PURCHASE is missing or restricted."
                log_event(session_id, merchant_id, actor_type, "CAPABILITY_VIOLATION", {"agent_id": agent_id, "capabilities": caps}, reason, "BLOCKED")
                return ChatResponse(
                    agent_reply=agent_reply,
                    cart_items=cart_items,
                    gating_passed=False,
                    gating_reason=reason,
                    payment_successful=False,
                    payment_details={},
                    payment_error=reason,
                    payment_link_url="",
                    decision_trace=[f"[FAIL] Capability Violation: {reason}"]
                )
                
    # 2. Gating Check (3-State Workflow)
    gating_start_time = time.time()
    gating_state, gating_reason, decision_trace = check_cart_limits(cart_items, merchant_id=merchant_id, session_id=session_id, agent_id=agent_id, intent=intent, mode=mode)
    gating_latency_ms = int((time.time() - gating_start_time) * 1000)
    
    gating_passed = (gating_state == "APPROVED")
    
    # Trust Ledger Update
    if agent_id and gating_state != "PENDING_APPROVAL":
        outcome = "CLEAN" if gating_state == "APPROVED" else "BLOCKED"
        update_trust_ledger(agent_id, merchant_id, outcome)
    
    total_latency_ms = int((time.time() - start_time) * 1000)
    
    liability_determination = None
    if gating_state == "APPROVED":
        if actor_type in ("ai_buyer", "mcp_agent"):
            merchant_cfg = get_merchant_config(merchant_id)
            floor = merchant_cfg.get("spend_cap_floor_inr", 0) if merchant_cfg else 0
            total_spend = sum(item.get("line_total", 0) for item in cart_items)
            if total_spend > floor:
                liability_determination = "AGENT_TRUST_ESCALATED"
            else:
                liability_determination = "AGENT_WITHIN_MANDATE"
        elif actor_type == "human":
            liability_determination = "MERCHANT_CONFIGURATION"
    
    log_event(
        session_id=session_id,
        merchant_id=merchant_id,
        actor_type=actor_type,
        event_type="GATING_CHECK",
        details={
            "cart": cart_items,
            "gating_state": gating_state,
            "decision_trace": decision_trace,
            "metrics": {
                "total_latency_ms": total_latency_ms,
                "llm_latency_ms": llm_latency_ms,
                "gating_latency_ms": gating_latency_ms
            }
        },
        reason=gating_reason,
        status=gating_state,
        liability_determination=liability_determination
    )
    
    total_inr = sum(item.get("line_total", 0) for item in cart_items)
    
    if gating_state == "PENDING_APPROVAL":
        approval_id = f"appr_{uuid.uuid4().hex[:12]}"
        create_pending_approval(approval_id, session_id, merchant_id, agent_id or "", cart_items, total_inr)
        
        return ChatResponse(
            agent_reply=agent_reply,
            cart_items=cart_items,
            gating_passed=False,
            gating_reason=f"Manager review required due to risk factors: {', '.join(decision_trace)}",
            payment_successful=False,
            payment_details={},
            payment_error="This cart requires manager approval. A request has been routed to the admin dashboard.",
            payment_link_url=f"/admin/approve?id={approval_id}",
            intent=intent,
            decision_trace=decision_trace
        )
    
    # 3. Payment
    payment_successful = False
    payment_details = {}
    payment_error = ""
    payment_link_url = ""
    
    if gating_passed and cart_items:
        # 8. Idempotency Check & Transaction Token (Scoped Single-Use Token)
        skus_sorted = "_".join(sorted([item["id"] for item in cart_items]))
        cart_hash = hashlib.sha256(f"{session_id}{skus_sorted}".encode()).hexdigest()[:40]
        total_inr = sum(item.get("price_inr", 0) for item in cart_items)
        
        # Get or create token (this ensures single-use for payment, while preserving idempotency for the retry attempt)
        transaction_token = get_or_create_transaction_token(session_id, cart_hash, merchant_id, total_inr)
        
        # Use token as receipt_id
        receipt_id = transaction_token
        
        idem = check_idempotency(receipt_id)
        if idem:
            payment_successful = idem["status"] == "SUCCESS"
            payment_details = idem.get("payment_link", {})
            payment_link_url = payment_details.get("short_url", "")
        else:
            description = f"Order for {merchant_id} — {len(cart_items)} items"
            
            success, payment_link, error = create_payment_link(total_inr, receipt_id, description)
            
            payment_successful = success
            payment_details = payment_link if success else {}
            payment_error = error
            if success and payment_link.get('short_url'):
                payment_link_url = payment_link.get('short_url')
            
            log_event(
                session_id=session_id,
                merchant_id=merchant_id,
                actor_type=actor_type,
                event_type="PAYMENT_ATTEMPT",
                details={"receipt_id": receipt_id, "amount_inr": total_inr, "payment_link": payment_link},
                reason=error if error else f"Payment link generated: {payment_link_url}",
                status="SUCCESS" if success else "FAILED"
            )
    elif gating_passed and not cart_items:
        payment_error = "Cart is empty, skipping payment."

    return ChatResponse(
        agent_reply=agent_reply,
        cart_items=cart_items,
        gating_passed=gating_passed,
        gating_reason=gating_reason,
        payment_successful=payment_successful,
        payment_details=payment_details,
        payment_error=payment_error,
        payment_link_url=payment_link_url,
        intent=intent,
        decision_trace=decision_trace
    )

# 1. Webhook Listener + Signature Verification
@app.get("/directory/agent/{agent_id}")
async def agent_directory_lookup(agent_id: str):
    from audit.logger import get_connection
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM agent_passport WHERE agent_id = ?", (agent_id,))
    row = cursor.fetchone()
    conn.close()
    
    if not row:
        return {
            "agent_id": agent_id,
            "verification_status": "New/Unverified",
            "network_trust_score": 50.0,
            "total_transactions": 0,
            "clean_transactions": 0,
            "first_seen_at": None
        }
        
    score = row["network_trust_score"]
    total = row["total_transactions"]
    
    # "Verified" if > 5 transactions and score > 70
    status = "Verified" if (total > 5 and score > 70) else "New/Unverified"
    if score < 40:
        status = "High Risk"
        
    return {
        "agent_id": agent_id,
        "verification_status": status,
        "network_trust_score": score,
        "total_transactions": total,
        "clean_transactions": row["clean_transactions"],
        "first_seen_at": row["first_seen_at"]
    }

@app.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request, x_razorpay_signature: str = Header(None)):
    payload = await request.body()
    secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
    
    expected_sig = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    if not x_razorpay_signature or not hmac.compare_digest(expected_sig, x_razorpay_signature):
        log_event("SYSTEM", "SYSTEM", "system", "SECURITY_EVENT", {}, "Invalid webhook signature", "FAILED")
        raise HTTPException(status_code=400, detail="Invalid signature")
        
    data = await request.json()
    event = data.get("event")
    receipt_id = data.get("payload", {}).get("payment_link", {}).get("entity", {}).get("receipt", "unknown")
    
    # Verify Single-Use Transaction Token
    if event == "payment_link.paid":
        from audit.logger import get_connection
        from datetime import datetime
        
        conn = get_connection()
        cursor = conn.cursor()
        
        now = datetime.utcnow().isoformat()
        cursor.execute("SELECT * FROM transaction_tokens WHERE token_id = ?", (receipt_id,))
        row = cursor.fetchone()
        
        if not row:
            conn.close()
            log_event("SYSTEM", "SYSTEM", "system", "SECURITY_EVENT", {"receipt_id": receipt_id}, "Webhook referenced unknown transaction token", "FAILED")
            raise HTTPException(status_code=400, detail="Unknown transaction token")
            
        if row["used"]:
            conn.close()
            log_event("SYSTEM", row["merchant_id"], "system", "SECURITY_EVENT", {"receipt_id": receipt_id}, "Webhook attempted double-use of transaction token", "FAILED")
            raise HTTPException(status_code=400, detail="Transaction token already used")
            
        if row["expires_at"] < now:
            conn.close()
            log_event("SYSTEM", row["merchant_id"], "system", "SECURITY_EVENT", {"receipt_id": receipt_id}, "Webhook referenced expired transaction token", "FAILED")
            raise HTTPException(status_code=400, detail="Transaction token expired")
            
        # Mark token as used
        cursor.execute("UPDATE transaction_tokens SET used = 1 WHERE token_id = ?", (receipt_id,))
        conn.commit()
        conn.close()
    
    if event in ["payment_link.paid", "payment.failed"]:
        status = "SUCCESS" if event == "payment_link.paid" else "FAILED"
        # Extract merchant_id from the token if possible, or fallback
        merchant_id = "SYSTEM"
        try:
            merchant_id = row["merchant_id"] if event == "payment_link.paid" and row else "SYSTEM"
        except:
            pass
            
        log_event("SYSTEM", merchant_id, "system", "WEBHOOK_EVENT", {"receipt_id": receipt_id, "event": event}, f"Webhook received: {event}", status)
        
    return {"status": "ok"}
    
from fastapi.responses import HTMLResponse

@app.get("/mock_checkout", response_class=HTMLResponse)
async def mock_checkout(id: str = ""):
    return f"""
    <html>
        <head><title>Razorpay Secure Checkout</title></head>
        <body style="font-family: sans-serif; text-align: center; margin-top: 100px; background-color: #f4f6f8;">
            <div style="background: white; max-width: 400px; margin: 0 auto; padding: 40px; border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.1);">
                <img src="https://razorpay.com/assets/razorpay-logo.svg" width="150" style="margin-bottom: 20px;">
                <h2 style="color: #0B1F3A;">Payment Successful</h2>
                <p style="color: #4CAF50; font-size: 48px; margin: 10px 0;">✓</p>
                <p style="color: #555;">Mock transaction <b>{id}</b> completed successfully in test mode.</p>
                <button onclick="window.close()" style="margin-top: 20px; padding: 10px 20px; background: #3366FF; color: white; border: none; border-radius: 4px; cursor: pointer; font-size: 16px;">Close Window</button>
            </div>
        </body>
    </html>
    """

@app.get("/pay", response_class=HTMLResponse)
async def pay_checkout(order_id: str, amount: int):
    razorpay_key = os.environ.get("RAZORPAY_KEY_ID", "")
    return f"""
    <html>
        <head><title>Ambit Secure Checkout</title></head>
        <body style="font-family: sans-serif; text-align: center; margin-top: 100px; background-color: #f4f6f8;">
            <h2>Redirecting to Secure Payment Gateway...</h2>
            <p>Please wait while we load your checkout.</p>
            <script src="https://checkout.razorpay.com/v1/checkout.js"></script>
            <script>
                var options = {{
                    "key": "{razorpay_key}",
                    "amount": "{amount}",
                    "currency": "INR",
                    "name": "Ambit Agentic Commerce",
                    "description": "Test Transaction",
                    "order_id": "{order_id}",
                    "handler": function (response) {{
                        document.body.innerHTML = '<div style="margin-top: 100px; text-align: center;"><h2>Payment Successful</h2><p style="color: #4CAF50; font-size: 48px;">✓</p><p>Razorpay Payment ID: ' + response.razorpay_payment_id + '</p><button onclick="window.close()" style="margin-top: 20px; padding: 10px 20px; background: #3366FF; color: white; border: none; border-radius: 4px; cursor: pointer; font-size: 16px;">Close Window</button></div>';
                    }},
                    "prefill": {{
                        "name": "Test Merchant Buyer",
                        "email": "buyer@testmerchant.com",
                        "contact": "9999999999"
                    }},
                    "theme": {{
                        "color": "#3399cc"
                    }}
                }};
                var rzp1 = new Razorpay(options);
                rzp1.on('payment.failed', function (response){{
                    alert("Payment Failed: " + response.error.description);
                }});
                window.onload = function() {{
                    rzp1.open();
                }};
            </script>
        </body>
    </html>
    """

# 2. Admin Hardening
def verify_admin(x_admin_token: str):
    expected_token = os.environ.get("ADMIN_TOKEN", "")
    if not x_admin_token or not hmac.compare_digest(x_admin_token.encode(), expected_token.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")

@app.post("/admin/mandates/issue")
async def issue_mandate(req: MandateIssueRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)
    
    mandate_id = f"mand_{uuid.uuid4().hex[:12]}"
    from datetime import datetime, timedelta
    issued_at_dt = datetime.utcnow()
    issued_at_dt = datetime.utcnow()
    expires_at_dt = issued_at_dt + timedelta(hours=req.expires_in_hours)
    
    issued_at = issued_at_dt.isoformat()
    expires_at = expires_at_dt.isoformat()
    
    allowed_categories_json = json.dumps(sorted(req.allowed_categories))
    
    # Signature: HMAC-SHA256(agent_id + merchant_id + allowed_categories + max_spend_inr + expires_at)
    payload = f"{req.agent_id}{req.merchant_id}{allowed_categories_json}{req.max_spend_inr}{expires_at}".encode()
    secret = os.environ.get("MANDATE_SECRET_KEY", "").encode()
    signature = hmac.new(secret, payload, hashlib.sha256).hexdigest()
    
    from audit.logger import get_connection
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO agent_mandates (mandate_id, agent_id, merchant_id, allowed_categories, max_spend_inr, issued_at, expires_at, signature)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', (mandate_id, req.agent_id, req.merchant_id, allowed_categories_json, req.max_spend_inr, issued_at, expires_at, signature))
    conn.commit()
    conn.close()
    
    log_event("SYSTEM", req.merchant_id, "admin", "MANDATE_ISSUED", {"mandate_id": mandate_id, "agent_id": req.agent_id}, f"Mandate issued for {req.max_spend_inr} INR", "SUCCESS")
    
    return {"status": "success", "mandate_id": mandate_id, "signature": signature}

@app.post("/admin/config")
async def update_config(req: AdminConfigRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)
    update_merchant_config(req.merchant_id, req.spend_cap_floor_inr, req.spend_cap_ceiling_inr, req.escalation_floor_inr, req.escalation_ceiling_inr, req.max_hardware_items, req.network_trust_weight, req.network_trust_enabled)
    return {"status": "success", "message": f"Updated config for {req.merchant_id}"}

@app.get("/admin/pending-approvals")
async def list_pending_approvals(request: Request, x_admin_token: Optional[str] = Header(None), merchant_id: Optional[str] = None):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)
    return {"approvals": get_pending_approvals(merchant_id)}

@app.post("/admin/approve/{approval_id}")
async def approve_cart(approval_id: str, request: Request, x_admin_token: Optional[str] = Header(None)):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)
    update_pending_approval(approval_id, "APPROVED")
    
    from audit.logger import get_pending_approval
    approval = get_pending_approval(approval_id)
    payment_link_url = ""
    if approval and approval.get("agent_id"):
        update_trust_ledger(approval["agent_id"], approval["merchant_id"], "CLEAN")
        
        # 1. Close the loop: Generate payment link
        session_id = approval["session_id"]
        merchant_id = approval["merchant_id"]
        total_inr = approval["amount"]
        cart_items = json.loads(approval["cart_details"])
        
        skus_sorted = "_".join(sorted([item["id"] for item in cart_items]))
        cart_hash = hashlib.sha256(f"{session_id}{skus_sorted}".encode()).hexdigest()[:40]
        
        transaction_token = get_or_create_transaction_token(session_id, cart_hash, merchant_id, total_inr)
        description = f"Approved Order for {merchant_id} — {len(cart_items)} items"
        
        success, payment_link, error = create_payment_link(total_inr, transaction_token, description)
        
        log_event(
            session_id=session_id,
            merchant_id=merchant_id,
            actor_type="admin",
            event_type="PAYMENT_ATTEMPT",
            details={"receipt_id": transaction_token, "amount_inr": total_inr, "payment_link": payment_link},
            reason=error if error else f"Admin approved. Payment link generated: {payment_link.get('short_url', '')}",
            status="SUCCESS" if success else "FAILED"
        )
        
        if success and payment_link.get("short_url"):
            payment_link_url = payment_link.get("short_url")

    merchant_id_for_log = approval["merchant_id"] if approval else "SYSTEM"
    log_event("SYSTEM", merchant_id_for_log, "admin", "APPROVAL_WORKFLOW", {"approval_id": approval_id}, "Admin approved pending cart.", "SUCCESS", liability_determination="MANUAL_OVERRIDE")
    return {"status": "success", "message": f"Approved {approval_id}", "payment_link_url": payment_link_url}

@app.post("/admin/reject/{approval_id}")
async def reject_cart(approval_id: str, request: Request, x_admin_token: Optional[str] = Header(None)):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)
    update_pending_approval(approval_id, "REJECTED")
    
    from audit.logger import get_pending_approval
    approval = get_pending_approval(approval_id)
    if approval and approval.get("agent_id"):
        update_trust_ledger(approval["agent_id"], approval["merchant_id"], "BLOCKED")
        
    log_event("SYSTEM", "SYSTEM", "admin", "APPROVAL_WORKFLOW", {"approval_id": approval_id}, "Admin rejected pending cart.", "SUCCESS")
    return {"status": "success", "message": f"Rejected {approval_id}"}

@app.get("/admin/verify-audit-integrity")
async def verify_integrity(request: Request, x_admin_token: Optional[str] = Header(None)):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)
    return verify_audit_integrity()

@app.post("/admin/purge-customer-data/{session_id}")
async def purge_pii(session_id: str, request: Request, x_admin_token: Optional[str] = Header(None)):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)
    purged = purge_customer_pii(session_id)
    return {"status": "success", "rows_purged": purged}

@app.post("/admin/reset")
async def reset_database(req: AdminResetRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)
    if req.confirmation != "RESET":
        raise HTTPException(status_code=400, detail="Invalid confirmation string. Must be 'RESET'.")
        
    log_event("SYSTEM", "SYSTEM", "admin", "DATABASE_RESET", {}, "Admin requested full database reset and archive.", "SUCCESS")
    archive_and_reset_db()
    
    return {"status": "success", "message": "Database archived and live tables reset successfully."}
