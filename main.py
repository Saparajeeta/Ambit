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
from dotenv import load_dotenv

# Load env before imports that use it
load_dotenv()

from agent.agent import process_request, get_items_from_skus
from gating.limits import check_cart_limits
from payments.razorpay_client import create_payment_link
from audit.logger import (
    log_event, log_chat_message, get_chat_history, update_merchant_config,
    check_idempotency, verify_audit_integrity, purge_customer_pii, get_merchant_config,
    create_pending_approval, update_pending_approval, get_pending_approvals, sanitize_for_log,
    archive_and_reset_db
)
from trust.ledger import update_trust_ledger
from seed_demo import seed_data, DB_PATH
from agent.agent import load_catalog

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
    agent_result = process_request(req.query, merchant_id=merchant_id, history=past_history, mode=mode, session_id=session_id)
    
    log_event(
        session_id=session_id,
        merchant_id=merchant_id,
        actor_type=actor_type,
        event_type="AGENT_ACTION",
        details={"query": req.query, "skus": agent_result.get("cart_skus", [])},
        reason=agent_result.get("reasoning", "")
    )
    
    cart_skus = agent_result.get("cart_skus", [])
    agent_reply = agent_result.get("reply_to_user", "")
    reasoning = agent_result.get("reasoning", "")
    
    # 1.5 Strict LLM Output Validation
    is_valid = True
    validation_error = ""
    
    if not isinstance(cart_skus, list) or not isinstance(agent_reply, str) or not isinstance(reasoning, str):
        is_valid = False
        validation_error = "Malformed JSON schema from LLM."
    else:
        # Validate that all SKUs exist for this merchant
        catalog = load_catalog()
        merchant_skus = {item["id"] for item in catalog if item["merchant_id"] == merchant_id}
        for sku in cart_skus:
            if not isinstance(sku, str) or sku not in merchant_skus:
                is_valid = False
                validation_error = f"Invalid or hallucinated SKU detected: {sku}"
                break
                
    if not is_valid:
        log_event(session_id, merchant_id, actor_type, "AGENT_OUTPUT_INVALID", {"raw_output": agent_result}, validation_error, "FAILED")
        return ChatResponse(
            agent_reply="I couldn't safely process that request. Let's try again.",
            cart_items=[],
            gating_passed=False,
            gating_reason="Agent output failed strict validation.",
            payment_successful=False,
            payment_details={},
            payment_error="",
            payment_link_url=""
        )
    
    if agent_reply:
        log_chat_message(session_id, "agent", agent_reply)
    
    cart_items = get_items_from_skus(cart_skus)
    
    # 2. Gating Check (3-State Workflow)
    gating_state, gating_reason = check_cart_limits(cart_items, merchant_id=merchant_id, session_id=session_id, agent_id=agent_id)
    
    gating_passed = (gating_state == "APPROVED")
    
    # Trust Ledger Update
    if agent_id:
        outcome = "CLEAN" if gating_state == "APPROVED" else "FLAGGED" if gating_state == "PENDING_APPROVAL" else "BLOCKED"
        update_trust_ledger(agent_id, merchant_id, outcome)
    
    log_event(
        session_id=session_id,
        merchant_id=merchant_id,
        actor_type=actor_type,
        event_type="GATING_CHECK",
        details={"cart": cart_items, "gating_state": gating_state},
        reason=gating_reason,
        status=gating_state
    )
    
    total_inr = sum(item.get("price_inr", 0) for item in cart_items)
    
    if gating_state == "PENDING_APPROVAL":
        approval_id = f"appr_{uuid.uuid4().hex[:12]}"
        create_pending_approval(approval_id, session_id, merchant_id, cart_items, total_inr)
        
        return ChatResponse(
            agent_reply=agent_reply,
            cart_items=cart_items,
            gating_passed=False,
            gating_reason=gating_reason,
            payment_successful=False,
            payment_details={},
            payment_error="This cart requires manager approval. A request has been routed to the admin dashboard.",
            payment_link_url=""
        )
    
    # 3. Payment
    payment_successful = False
    payment_details = {}
    payment_error = ""
    payment_link_url = ""
    
    if gating_passed and cart_items:
        # 8. Idempotency Check
        skus_sorted = "_".join(sorted([item["id"] for item in cart_items]))
        receipt_id = hashlib.sha256(f"{session_id}{skus_sorted}".encode()).hexdigest()[:40]
        
        idem = check_idempotency(receipt_id)
        if idem:
            payment_successful = idem["status"] == "SUCCESS"
            payment_details = idem.get("payment_link", {})
            payment_link_url = payment_details.get("short_url", "")
        else:
            total_inr = sum(item.get("price_inr", 0) for item in cart_items)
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
        payment_link_url=payment_link_url
    )

# 1. Webhook Listener + Signature Verification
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
    
    if event in ["payment_link.paid", "payment.failed"]:
        status = "SUCCESS" if event == "payment_link.paid" else "FAILED"
        log_event("SYSTEM", "SYSTEM", "system", "WEBHOOK_EVENT", {"receipt_id": receipt_id, "event": event}, f"Webhook received: {event}", status)
        
    return {"status": "ok"}

# 2. Admin Hardening
def verify_admin(x_admin_token: str):
    expected_token = os.environ.get("ADMIN_TOKEN", "super_secret_admin_token_123")
    if not x_admin_token or not hmac.compare_digest(x_admin_token.encode(), expected_token.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")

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
    log_event("SYSTEM", "SYSTEM", "admin", "APPROVAL_WORKFLOW", {"approval_id": approval_id}, "Admin approved pending cart.", "SUCCESS")
    # In a real system, this would now trigger Razorpay payment links or Reserve Pay settlement.
    return {"status": "success", "message": f"Approved {approval_id}"}

@app.post("/admin/reject/{approval_id}")
async def reject_cart(approval_id: str, request: Request, x_admin_token: Optional[str] = Header(None)):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)
    update_pending_approval(approval_id, "REJECTED")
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
