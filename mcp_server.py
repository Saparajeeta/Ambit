# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

from mcp.server.fastmcp import FastMCP
from typing import List
import uuid
import json
import os
import hashlib

from agent.agent import load_catalog, get_items_from_skus
from gating.limits import check_cart_limits
from audit.logger import log_event, create_pending_approval, get_merchant_config
from trust.ledger import update_trust_ledger

# Initialize FastMCP Server
mcp = FastMCP("Ambit")

def authenticate_merchant(merchant_id: str, x_merchant_key: str) -> bool:
    config = get_merchant_config(merchant_id)
    if not config:
        return False
    expected_hash = config.get("api_key_hash")
    provided_hash = hashlib.sha256(x_merchant_key.encode()).hexdigest()
    import hmac
    return hmac.compare_digest(expected_hash, provided_hash)

@mcp.tool()
def search_catalog(query: str, merchant_id: str, x_merchant_key: str) -> str:
    """
    Search the Razorpay catalog for products.
    Requires the merchant_id and their secure x_merchant_key.
    Returns a JSON string of relevant products.
    """
    if not authenticate_merchant(merchant_id, x_merchant_key):
        return json.dumps({"error": "Unauthorized: Invalid Merchant Key"})
        
    catalog = load_catalog()
    # Basic keyword search since we don't want to spin up ChromaDB just for the tool if not needed, 
    # but we can use the existing ChromaDB logic if we import it.
    # To keep the MCP server lightweight and deterministic, we'll do a simple filter.
    results = [item for item in catalog if item["merchant_id"] == merchant_id]
    
    # Simple keyword match
    query_lower = query.lower()
    filtered = []
    for r in results:
        if query_lower in r['name'].lower() or query_lower in r['description'].lower() or query_lower in r['category'].lower():
            filtered.append(r)
            
    if not filtered:
        return json.dumps(results[:5]) # Return top 5 as fallback
    return json.dumps(filtered[:5])

@mcp.tool()
def submit_cart(skus: List[str], merchant_id: str, x_merchant_key: str, session_id: str = "", agent_id: str = "") -> str:
    """
    Propose a cart of SKUs for gating evaluation.
    Requires the merchant_id and their secure x_merchant_key.
    Returns a JSON string indicating if the cart was APPROVED, PENDING_APPROVAL, or BLOCKED, and the reasoning.
    """
    if not authenticate_merchant(merchant_id, x_merchant_key):
        return json.dumps({"error": "Unauthorized: Invalid Merchant Key"})
        
    if not session_id:
        session_id = f"mcp_{uuid.uuid4().hex[:12]}"
        
    actor_type = "mcp_agent"
    
    # 1. Validate SKUs
    catalog = load_catalog()
    merchant_skus = {item["id"] for item in catalog if item["merchant_id"] == merchant_id}
    
    for sku in skus:
        if sku not in merchant_skus:
            log_event(session_id, merchant_id, actor_type, "AGENT_OUTPUT_INVALID", {"raw_skus": skus}, f"Invalid or hallucinated SKU detected: {sku}", "FAILED")
            return json.dumps({"status": "ERROR", "reason": f"Invalid SKU: {sku}"})
            
    cart_items = get_items_from_skus(skus)
    
    # 2. Gating Check (3-State Workflow)
    gating_state, gating_reason = check_cart_limits(cart_items, merchant_id=merchant_id, session_id=session_id, agent_id=agent_id)
    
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
        
    return json.dumps({
        "status": gating_state,
        "reason": gating_reason,
        "total_inr": total_inr
    })

if __name__ == "__main__":
    print("Starting Ambit MCP Server...")
    mcp.run()
