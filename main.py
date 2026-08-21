from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from typing import List, Dict, Any, Optional
import uuid
import time
import sqlite3
import os
from dotenv import load_dotenv

# Load env before imports that use it
load_dotenv()

from agent.agent import process_request, get_items_from_skus
from gating.limits import check_cart_limits
from payments.razorpay_client import create_payment_link
from audit.logger import log_event, log_chat_message, get_chat_history, update_merchant_config
from seed_demo import seed_data, DB_PATH

app = FastAPI(title="Ambit Bounded Checkout API")

@app.on_event("startup")
def startup_event():
    # Auto-seed DB on cold start if empty
    if not os.path.exists(DB_PATH):
        print("Empty database detected on startup. Seeding...")
        seed_data()
    else:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM logs")
        count = cursor.fetchone()[0]
        conn.close()
        if count == 0:
            print("Empty logs detected on startup. Seeding...")
            seed_data()

class ChatRequest(BaseModel):
    query: str
    session_id: str = "default_session"
    merchant_id: str = "merchant_a"
    actor_type: str = "human"

class AdminConfigRequest(BaseModel):
    merchant_id: str
    spend_cap_inr: int
    max_hardware_items: int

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
async def chat_endpoint(req: ChatRequest):
    session_id = req.session_id
    merchant_id = req.merchant_id
    actor_type = req.actor_type
    
    # [SECURITY BOUNDARY]: The AI agent NEVER writes to merchant_config. 
    # It only has read-access via the gating layer down the chain.
    
    # Log user message to memory
    log_chat_message(session_id, "user", req.query)
    
    # Fetch history
    history = get_chat_history(session_id)
    
    past_history = history[:-1] if len(history) > 0 else []
    agent_result = process_request(req.query, merchant_id=merchant_id, history=past_history)
    
    # Log agent action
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
    
    # Log agent reply to memory
    if agent_reply:
        log_chat_message(session_id, "agent", agent_reply)
    
    cart_items = get_items_from_skus(cart_skus)
    
    # 2. Gating Check
    gating_passed, gating_reason = check_cart_limits(cart_items, merchant_id=merchant_id)
    
    # Log gating check
    log_event(
        session_id=session_id,
        merchant_id=merchant_id,
        actor_type=actor_type,
        event_type="GATING_CHECK",
        details={"cart": cart_items},
        reason=gating_reason,
        status="APPROVED" if gating_passed else "BLOCKED"
    )
    
    # 3. Payment
    payment_successful = False
    payment_details = {}
    payment_error = ""
    payment_link_url = ""
    
    if gating_passed and cart_items:
        receipt_id = f"rcpt_{int(time.time())}"
        total_inr = sum(item.get("price_inr", 0) for item in cart_items)
        description = f"Order for {merchant_id} — {len(cart_items)} items"
        
        success, payment_link, error = create_payment_link(total_inr, receipt_id, description)
        
        payment_successful = success
        payment_details = payment_link if success else {}
        payment_error = error
        if success and payment_link.get('short_url'):
            payment_link_url = payment_link.get('short_url')
        
        # Log payment attempt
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

@app.post("/admin/config")
async def update_config(req: AdminConfigRequest, x_admin_token: Optional[str] = Header(None)):
    """
    Admin-only route to securely update dynamic gating limits.
    """
    if x_admin_token != "super_secret_admin_token_123":
        raise HTTPException(status_code=401, detail="Unauthorized")
        
    update_merchant_config(req.merchant_id, req.spend_cap_inr, req.max_hardware_items)
    return {"status": "success", "message": f"Updated config for {req.merchant_id}"}
