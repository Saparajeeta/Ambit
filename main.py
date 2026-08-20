from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from typing import List, Dict, Any
import uuid
import time
from dotenv import load_dotenv

# Load env before imports that use it
load_dotenv()

from agent.agent import process_request, get_items_from_skus
from gating.limits import check_cart_limits
from payments.razorpay_client import create_test_order
from audit.logger import log_event

app = FastAPI(title="Ambit Bounded Checkout API")

class ChatRequest(BaseModel):
    query: str
    session_id: str = "default_session"

class ChatResponse(BaseModel):
    agent_reply: str
    cart_items: List[Dict[str, Any]]
    gating_passed: bool
    gating_reason: str
    payment_successful: bool
    payment_details: Dict[str, Any]
    payment_error: str

@app.get("/")
async def root():
    return RedirectResponse(url="/docs")

@app.post("/chat", response_model=ChatResponse)
async def chat_endpoint(req: ChatRequest):
    session_id = req.session_id
    
    # 1. Agent processes request
    agent_result = process_request(req.query)
    
    # Log agent action
    log_event(
        session_id=session_id,
        event_type="AGENT_ACTION",
        details={"query": req.query, "skus": agent_result.get("cart_skus", [])},
        reason=agent_result.get("reasoning", "")
    )
    
    cart_skus = agent_result.get("cart_skus", [])
    agent_reply = agent_result.get("reply_to_user", "")
    
    cart_items = get_items_from_skus(cart_skus)
    
    # 2. Gating Check
    gating_passed, gating_reason = check_cart_limits(cart_items)
    
    # Log gating check
    log_event(
        session_id=session_id,
        event_type="GATING_CHECK",
        details={"cart": cart_items},
        reason=gating_reason,
        status="APPROVED" if gating_passed else "BLOCKED"
    )
    
    # 3. Payment
    payment_successful = False
    payment_details = {}
    payment_error = ""
    
    if gating_passed and cart_items:
        receipt_id = f"rcpt_{int(time.time())}"
        total_inr = sum(item.get("price_inr", 0) for item in cart_items)
        
        success, order, error = create_test_order(total_inr, receipt_id)
        
        payment_successful = success
        payment_details = order if success else {}
        payment_error = error
        
        # Log payment attempt
        log_event(
            session_id=session_id,
            event_type="PAYMENT_ATTEMPT",
            details={"receipt_id": receipt_id, "amount_inr": total_inr, "order_details": order},
            reason=error if error else "Order created successfully",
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
        payment_error=payment_error
    )
