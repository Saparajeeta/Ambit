# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import List, Dict, Any, Optional, Literal
import logging
import uuid
import time
import sqlite3
import os
import hmac
import hashlib
import re
import json
from datetime import datetime
from dotenv import load_dotenv

# Load env before imports that use it
load_dotenv(override=False)  # real environment variables win over .env

from agent.agent import process_request, get_items_from_cart_request
from payments.razorpay_client import create_payment_link
from audit.logger import (
    log_event, log_chat_message, get_chat_history, update_merchant_config,
    verify_audit_integrity, purge_customer_pii, get_merchant_config,
    update_pending_approval, get_pending_approvals, sanitize_for_log,
    archive_and_reset_db,
)
from trust.ledger import update_trust_ledger
from core.security import verify_admin, check_admin_rate_limit
from identity import agents as agent_identity
from identity.mandates import verify_agent_mandate, resolve_mandate, issue_mandate as _issue_mandate
from checkout import service as checkout_service
from payments.lifecycle import get_order as lifecycle_get_order
from checkout.service import get_or_create_transaction_token
from payments import lifecycle
from routes.control_plane import router as control_plane_router
from routes.buyer_controls import router as buyer_controls_router
from routes.network import router as network_router
from principals import service as principals_service
from seed_demo import seed_data, DB_PATH
from agent.agent import load_catalog
from growth.readiness import calculate_agent_readiness

logger = logging.getLogger("ambit.api")
if not logging.getLogger().handlers:
    logging.basicConfig(level=os.environ.get("AMBIT_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="Ambit Bounded Checkout API (Hardened)")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Baseline response hardening. HSTS is only meaningful behind TLS, so it is opt-in."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cache-Control", "no-store")
    if os.environ.get("AMBIT_ENABLE_HSTS", "").lower() in ("1", "true", "yes"):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.get("/health", include_in_schema=False)
def health():
    """Liveness + DB readiness probe for load balancers / uptime monitors. No secrets, no auth."""
    try:
        conn = sqlite3.connect(DB_PATH, timeout=2)
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
    except Exception:
        return JSONResponse(status_code=503, content={"status": "degraded", "db": "unavailable"})
    return {"status": "ok", "db": "ok"}

# 9. CORS Lockdown
frontend_origin = os.environ.get("FRONTEND_URL", "http://localhost:8501")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[frontend_origin],
    allow_credentials=False,  # auth is header-token based; no cookies are ever issued
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(control_plane_router)
app.include_router(buyer_controls_router)
app.include_router(network_router)

# 10. Structured Error Responses
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    code = getattr(exc, "status_code", 500)
    if code >= 500:
        # Never echo internals (stack text, SQL, paths) to clients; log the detail server-side.
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        msg = "Internal server error"
    else:
        msg = getattr(exc, "detail", str(exc))
    sanitized_msg = sanitize_for_log(str(msg))
    return JSONResponse(status_code=code, content={"error": True, "code": str(code), "message": sanitized_msg})

@app.on_event("startup")
def startup_event():
    # 7. Environment Safety Check
    if not os.environ.get('RAZORPAY_KEY_ID', '').startswith('rzp_test_'):
        raise RuntimeError("CRITICAL: Ambit must only be run with Razorpay test keys (rzp_test_...)")
        
    admin_token = os.environ.get("ADMIN_TOKEN", "")
    mandate_secret = os.environ.get("MANDATE_SECRET_KEY", "")
    webhook_secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
    
    placeholders = ["", "super_secret_admin_token_123", "fallback_mandate_secret",
                    "your_secure_admin_token_here", "your_secure_mandate_secret_here", "your_secure_webhook_secret_here"]
    
    if admin_token in placeholders or mandate_secret in placeholders or webhook_secret in placeholders:
        raise RuntimeError("CRITICAL SECURITY ERROR: One or more required secrets (ADMIN_TOKEN, MANDATE_SECRET_KEY, RAZORPAY_WEBHOOK_SECRET) are missing or using fallback placeholder values. You must configure strong random secrets in your environment before starting the server.")
        
    # Auto-seed DB on cold start if empty
    if not os.path.exists(DB_PATH):
        logger.info("Empty database detected on startup. Seeding...")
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
            logger.info("Empty logs detected on startup. Seeding...")
            seed_data()

# 2 & 3. Rate Limiting State
chat_rate_limits = {}
chat_ip_limits = {}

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


class ChatRequest(BaseModel):
    # Bounded inputs: stops oversized prompts (LLM cost / DoS) and unknown actor types.
    query: str = Field(..., min_length=1, max_length=2000)
    session_id: str = Field("default_session", min_length=1, max_length=128)
    merchant_id: str = Field("merchant_a", min_length=1, max_length=64)
    actor_type: Literal["human", "ai_buyer", "mcp_agent"] = "human"
    agent_id: str = Field("", max_length=128)
    mode: str = Field("upsell", max_length=32)
    mandate_id: str = Field("", max_length=128)


class MandateIssueRequest(BaseModel):
    agent_id: str
    merchant_id: str
    allowed_categories: List[str]
    max_spend_inr: int
    expires_in_hours: int = 24
    budget_inr: Optional[int] = None   # cumulative budget (Reserve-Pay style). None = per-cart limit only
    principal_id: Optional[str] = None  # the human who delegated (enables buyer controls / step-up)
    policy: Optional[Dict[str, Any]] = None  # daily_cap_inr, max_txn_per_day, allowed_hours_ist, step_up_above_inr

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
    order_id: str = ""
    approval_id: str = ""
    step_up_required: bool = False
    verifiable_receipt: str = ""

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


AGENT_ACTORS = agent_identity.AGENT_ACTORS


def _authenticate_agent(request: Request, raw_body: bytes, session_id: str, merchant_id: str,
                        actor_type: str, agent_id: str) -> Optional[Dict[str, Any]]:
    """
    Proves WHO the agent is. Returns the signature proof (stored in the audit chain) or None.
    Raises 401 in enforce mode. Software agents cannot opt out by omitting agent_id.
    """
    needs_identity = bool(agent_id) or actor_type in AGENT_ACTORS
    if not needs_identity:
        return None
    enforce = agent_identity.agent_auth_mode() == "enforce"
    if not agent_id:
        if enforce:
            log_event(session_id, merchant_id, actor_type, "SECURITY_EVENT", {"actor_type": actor_type},
                      "Agent actor attempted checkout without an agent_id", "FAILED")
            raise HTTPException(status_code=401, detail="Agent actors must supply a registered agent_id and sign their requests.")
        return None
    result = agent_identity.verify_signed_request("POST", request.url.path, raw_body, request.headers, agent_id)
    if result.ok:
        return result.proof
    log_event(session_id, merchant_id, actor_type, "SECURITY_EVENT",
              {"agent_id": agent_id, "key_id": result.key_id, "code": result.code}, f"Agent authentication failed: {result.reason}",
              "FAILED" if enforce else "FLAGGED")
    if enforce:
        raise HTTPException(status_code=401, detail=f"Agent authentication failed ({result.code}): {result.reason}")
    return None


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

    # 0.5 Agent Identity (cryptographic - replaces trusting a self-declared string)
    agent_proof = _authenticate_agent(request, await request.body(), session_id, merchant_id, actor_type, agent_id)
    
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
        details={"query": req.query, "intent": agent_result.get("intent", {}), "cart_items": agent_result.get("cart_items", []),
                 "agent_id": agent_id or None},
        reason=agent_result.get("reasoning", "")
    )
    
    cart_items_req = agent_result.get("cart_items", [])
    agent_reply = agent_result.get("reply_to_user", "")
    reasoning = agent_result.get("reasoning", "")
    intent = agent_result.get("intent", {})
    
    # 1.5 Strict LLM Output Validation (schema + real catalog: SKU, purchasable, stock, quantity)
    validation_error = ""
    if not isinstance(agent_reply, str) or not isinstance(reasoning, str) or not isinstance(intent, dict):
        validation_error = "Malformed JSON schema from LLM."
    else:
        validation_error = checkout_service.validate_cart_request(cart_items_req, merchant_id) or ""
    is_valid = not validation_error
                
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

    # 2. Mandate -> capability -> deterministic gating -> audit -> (approval queue | Razorpay order)
    result = checkout_service.process_cart_proposal(
        cart_items=cart_items, merchant_id=merchant_id, session_id=session_id, actor_type=actor_type,
        agent_id=agent_id, mode=mode, intent=intent, mandate_id=req.mandate_id, agent_proof=agent_proof,
        llm_latency_ms=llm_latency_ms,
    )

    return ChatResponse(
        agent_reply=agent_reply,
        cart_items=cart_items,
        gating_passed=result.gating_passed,
        gating_reason=result.gating_reason,
        payment_successful=result.payment_successful,
        payment_details=result.payment_details,
        payment_error=result.payment_error,
        payment_link_url=result.payment_link_url,
        intent=intent if result.blocked_stage not in ("MANDATE", "CAPABILITY") else None,
        decision_trace=result.decision_trace or None,
        order_id=result.order_id,
        approval_id=result.approval_id,
        step_up_required=result.step_up_required,
        verifiable_receipt=_receipt_for(result.order_id),
    )


def _receipt_for(order_id: str) -> str:
    if not order_id:
        return ""
    try:
        return lifecycle_get_order(order_id).get("receipt_jws") or ""
    except Exception:
        return ""


# 1. Agentic Directory (pre-transaction lookup of an agent's standing)
@app.get("/directory/agent/{agent_id}")
async def agent_directory_lookup(agent_id: str):
    from audit.logger import get_connection
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM agent_passport WHERE agent_id = ?", (agent_id,))
    row = cursor.fetchone()
    conn.close()
    identity = agent_identity.get_agent_identity(agent_id)
    
    if not row:
        return {
            "agent_id": agent_id,
            "verification_status": "New/Unverified",
            "network_trust_score": 50.0,
            "total_transactions": 0,
            "clean_transactions": 0,
            "first_seen_at": None,
            **identity,
        }
        
    score = row["network_trust_score"]
    total = row["total_transactions"]
    
    # "Verified" if > 5 transactions and score > 70
    status = "Verified" if (total > 5 and score > 70) else "New/Unverified"
    if score < 40:
        status = "High Risk"
    # Reputation attached to a string is not reputation: "Verified" needs a registered key.
    if status == "Verified" and identity["cryptographic_identity"] != "registered":
        status = "Reputation only (no registered key)"
        
    return {
        "agent_id": agent_id,
        "verification_status": status,
        "network_trust_score": score,
        "total_transactions": total,
        "clean_transactions": row["clean_transactions"],
        "disputed_attempts": row["disputed_attempts"] if "disputed_attempts" in row.keys() else 0,
        "first_seen_at": row["first_seen_at"],
        **identity,
    }

@app.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request, x_razorpay_signature: str = Header(None),
                           x_razorpay_event_id: Optional[str] = Header(None)):
    payload = await request.body()
    secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
    
    expected_sig = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    if not x_razorpay_signature or not hmac.compare_digest(expected_sig, x_razorpay_signature):
        log_event("SYSTEM", "SYSTEM", "system", "SECURITY_EVENT", {}, "Invalid webhook signature", "FAILED")
        raise HTTPException(status_code=400, detail="Invalid signature")

    try:
        data = json.loads(payload or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Malformed JSON body")
    event = data.get("event")

    # Razorpay may deliver the same event more than once: acknowledge duplicates (200) instead of failing.
    event_id = lifecycle.derive_event_id(x_razorpay_event_id, payload)
    if lifecycle.is_processed(event_id):
        return {"status": "duplicate", "event_id": event_id}

    # Legacy Payment-Link flow: the receipt is a single-use scoped token.
    if event == "payment_link.paid":
        receipt_id = data.get("payload", {}).get("payment_link", {}).get("entity", {}).get("receipt", "unknown")
        from audit.logger import get_connection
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
        cursor.execute("UPDATE transaction_tokens SET used = 1 WHERE token_id = ?", (receipt_id,))
        conn.commit()
        conn.close()

    result = lifecycle.process_webhook(payload, x_razorpay_event_id)
    # Whatever the event, a captured payment consumes the single-use token behind the order.
    if event in ("payment.captured", "order.paid") and result.get("order_id"):
        order = lifecycle.get_order(result["order_id"])
        if order.get("receipt"):
            from audit.logger import get_connection
            c = get_connection()
            c.execute("UPDATE transaction_tokens SET used = 1 WHERE token_id = ?", (order["receipt"],))
            c.commit()
            c.close()
    return {"status": "ok", **{k: v for k, v in result.items() if k in ("event_id", "effects", "order_id")}, "outcome": result.get("status")}


@app.get("/mock_checkout", response_class=HTMLResponse)
async def mock_checkout(id: str = ""):
    import html
    return f"""
    <html>
        <head><title>Razorpay Secure Checkout (simulated)</title></head>
        <body style="font-family: sans-serif; text-align: center; margin-top: 100px; background-color: #f4f6f8;">
            <div style="background: white; max-width: 420px; margin: 0 auto; padding: 40px; border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.1);">
                <h2 style="color: #0B1F3A;">Simulated checkout</h2>
                <p style="color: #555;">Order <b>{html.escape(id)}</b> was created in <b>simulation mode</b> (AMBIT_SIMULATE_PAYMENTS).<br>No money moves. Drive its lifecycle with signed webhooks - see <code>demo_agent_lifecycle.py</code>.</p>
                <button onclick="window.close()" style="margin-top: 20px; padding: 10px 20px; background: #3366FF; color: white; border: none; border-radius: 4px; cursor: pointer; font-size: 16px;">Close Window</button>
            </div>
        </body>
    </html>
    """


@app.get("/pay", response_class=HTMLResponse)
async def pay_checkout(order_id: str):
    """
    Hosts Razorpay Standard Checkout for an order Ambit created.
    Amount/order are read from OUR database (never from the URL) and values are JSON-encoded
    into the script, so the page cannot be used for reflected XSS or amount tampering.
    """
    order = lifecycle.get_order(order_id)
    if not order or order["simulated"]:
        raise HTTPException(status_code=404, detail="Unknown order")
    options = {
        "key": os.environ.get("RAZORPAY_KEY_ID", ""),
        "amount": order["amount_inr"] * 100,
        "currency": "INR",
        "name": "Ambit Agentic Commerce",
        "description": "Agent-initiated purchase (test mode)",
        "order_id": order["order_id"],
    }
    options_json = json.dumps(options).replace("</", "<\\/")
    verify_url = json.dumps("/payments/verify")
    return f"""
    <html>
        <head><title>Ambit Secure Checkout</title></head>
        <body style="font-family: sans-serif; text-align: center; margin-top: 100px; background-color: #f4f6f8;">
            <h2>Opening secure payment...</h2>
            <script src="https://checkout.razorpay.com/v1/checkout.js"></script>
            <script>
                var options = {options_json};
                options.handler = function (response) {{
                    // The browser callback alone proves nothing: have the server verify the signature.
                    fetch({verify_url}, {{method: "POST", headers: {{"Content-Type": "application/json"}},
                        body: JSON.stringify(response)}}).then(function (r) {{ return r.json(); }}).then(function (j) {{
                        document.body.textContent = j.verified ? "Payment received. Confirmation is on its way." : "Could not verify payment signature.";
                    }});
                }};
                var rzp1 = new Razorpay(options);
                rzp1.on('payment.failed', function (response) {{ alert("Payment Failed: " + response.error.description); }});
                window.onload = function() {{ rzp1.open(); }};
            </script>
        </body>
    </html>
    """


# 2. Admin Hardening (verify_admin / check_admin_rate_limit live in core/security.py)

@app.post("/admin/mandates/issue")
async def issue_mandate(req: MandateIssueRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)
    try:
        issued = _issue_mandate(req.agent_id, req.merchant_id, req.allowed_categories, req.max_spend_inr,
                                req.expires_in_hours, req.budget_inr, req.principal_id, req.policy)
        if req.principal_id and not principals_service.get_principal(req.principal_id):
            raise ValueError(f"unknown principal_id {req.principal_id}")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    log_event("SYSTEM", req.merchant_id, "admin", "MANDATE_ISSUED",
              {"mandate_id": issued["mandate_id"], "agent_id": req.agent_id, "budget_inr": req.budget_inr},
              f"Mandate issued for {req.max_spend_inr} INR per cart" + (f", {req.budget_inr} INR total budget" if req.budget_inr else ""), "SUCCESS")
    return {"status": "success", "mandate_id": issued["mandate_id"], "signature": issued["signature"],
            "expires_at": issued["expires_at"], "budget_inr": issued["budget_inr"],
            "principal_id": issued["principal_id"], "policy": issued["policy"]}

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
    hidden = {"otp_hash", "otp_expires_at", "otp_attempts"}
    return {"approvals": [{k: v for k, v in a.items() if k not in hidden}
                          for a in get_pending_approvals(merchant_id) if a.get("approver_type", "MERCHANT") == "MERCHANT"]}

@app.post("/admin/approve/{approval_id}")
async def approve_cart(approval_id: str, request: Request, x_admin_token: Optional[str] = Header(None)):
    check_admin_rate_limit(request.client.host)
    verify_admin(x_admin_token)

    from audit.logger import get_pending_approval
    approval = get_pending_approval(approval_id)
    if not approval:
        raise HTTPException(status_code=404, detail="Unknown approval id")
    if approval["status"] != "PENDING":
        raise HTTPException(status_code=409, detail=f"Approval already {approval['status']}")
    if approval.get("approver_type") == "PRINCIPAL":
        raise HTTPException(status_code=409, detail="This purchase requires the buyer's own step-up approval; "
                                                    "a merchant override is not permitted.")

    payment_link_url = ""
    order_id = ""
    cart_items = json.loads(approval["cart_details"])
    mandate_id = approval.get("mandate_id") or ""

    # A human override must still respect a revoked mandate / exhausted budget.
    if approval.get("agent_id"):
        ok, reason, mid = resolve_mandate(
            approval["agent_id"], approval["merchant_id"], mandate_id, [{**i} for i in cart_items])
        # Per-cart max_spend was already enforced at proposal time; here only revocation/expiry/budget matter.
        if not ok and ("revoked" in reason or "expired" in reason or "budget" in reason or "signature" in reason):
            update_pending_approval(approval_id, "REJECTED")
            log_event(approval["session_id"], approval["merchant_id"], "admin", "MANDATE_VIOLATION",
                      {"approval_id": approval_id, "mandate_id": mid}, f"Approval refused: {reason}", "BLOCKED")
            raise HTTPException(status_code=409, detail=f"Cannot approve: {reason}")
        mandate_id = mid or mandate_id

    update_pending_approval(approval_id, "APPROVED")

    if approval.get("agent_id"):
        update_trust_ledger(approval["agent_id"], approval["merchant_id"], "CLEAN")

    # Close the loop: budget hold -> Razorpay order -> order record
    paid = checkout_service.execute_payment(
        cart_items=cart_items, merchant_id=approval["merchant_id"], session_id=approval["session_id"],
        agent_id=approval.get("agent_id") or "", actor_type="ai_buyer" if approval.get("agent_id") else "human",
        mandate_id=mandate_id, liability="MANUAL_OVERRIDE", approval_id=approval_id, log_actor="admin")
    payment_link_url, order_id = paid.payment_link_url, paid.order_id
    if not paid.payment_successful:
        update_pending_approval(approval_id, "PENDING")   # nothing was charged; leave it actionable
        raise HTTPException(status_code=502, detail=f"Approval recorded but payment order failed: {paid.payment_error}")

    log_event("SYSTEM", approval["merchant_id"], "admin", "APPROVAL_WORKFLOW", {"approval_id": approval_id, "order_id": order_id},
              "Admin approved pending cart.", "SUCCESS", liability_determination="MANUAL_OVERRIDE")
    return {"status": "success", "message": f"Approved {approval_id}", "payment_link_url": payment_link_url, "order_id": order_id}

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


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
