# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Ambit Guard - an MCP server that puts policy IN FRONT of payment execution.

Razorpay's official MCP server exposes powerful money-moving tools (create_order,
create_payment_link, initiate_payment, capture_payment, create_refund, ...) to any agent that holds
the API key.  Nothing in that tool surface knows *which* agent is calling, what it was authorised to
spend, or whether this purchase matches what the human asked for.  Ambit Guard is the layer you point
agents at instead: same intent ("buy this"), but every call is authenticated per agent, checked against
a signed mandate and budget, gated deterministically, audited, and only then turned into a Razorpay order
by the *same* pipeline the HTTP API uses (checkout/service.py).

Tools
-----
search_catalog       read-only catalog search for one merchant
submit_cart          propose a cart -> APPROVED (order + payment link) / PENDING_APPROVAL / BLOCKED
get_order_status     lifecycle state of an order (CREATED / ATTEMPTED / PAID, refunds, disputes)
check_agent_standing Agentic-Directory lookup: trust score + whether a cryptographic key is registered
verify_receipt       verify a signed verifiable-intent receipt (what the human authorised, which agent, which cart)

Agents sign each submit_cart call (see identity/client.py: AgentSigner.sign_tool_call).
"""
import hashlib
import hmac
import json
import time
import uuid
from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import FastMCP

from agent.agent import get_items_from_cart_request, load_catalog
from audit.logger import get_connection, get_merchant_config, log_event
from checkout import service
from identity import agents
from identity.client import canonical_json
from payments import lifecycle

mcp = FastMCP("Ambit Guard")


def authenticate_merchant(merchant_id: str, x_merchant_key: str) -> bool:
    config = get_merchant_config(merchant_id)
    if not config or not x_merchant_key:
        return False
    provided_hash = hashlib.sha256(x_merchant_key.encode()).hexdigest()
    return hmac.compare_digest(config.get("api_key_hash", ""), provided_hash)


def _err(msg: str, **extra) -> str:
    return json.dumps({"status": "ERROR", "reason": msg, **extra})


# ----------------------------------------------------------------------------------------------
def search_catalog_impl(query: str, merchant_id: str, x_merchant_key: str) -> str:
    if not authenticate_merchant(merchant_id, x_merchant_key):
        return json.dumps({"error": "Unauthorized: Invalid Merchant Key"})
    items = [i for i in load_catalog() if i["merchant_id"] == merchant_id and i.get("purchasable", True)]
    q = query.lower()
    hits = [i for i in items if q in i["name"].lower() or q in i["description"].lower() or q in i["category"].lower()]
    return json.dumps([{k: i[k] for k in ("id", "name", "price_inr", "category", "description")} for i in (hits or items)[:5]])


def submit_cart_impl(skus: List[str], merchant_id: str, x_merchant_key: str, agent_id: str = "",
                     agent_auth: Optional[Dict[str, str]] = None, session_id: str = "", mandate_id: str = "",
                     quantities: Optional[List[int]] = None) -> str:
    if not authenticate_merchant(merchant_id, x_merchant_key):
        return json.dumps({"error": "Unauthorized: Invalid Merchant Key"})
    session_id = session_id or f"mcp_{uuid.uuid4().hex[:12]}"
    actor_type = "mcp_agent"

    # 1. Who is calling? MCP agents are software agents: they must prove it.
    enforce = agents.agent_auth_mode() == "enforce"
    proof = None
    if not agent_id:
        if enforce:
            log_event(session_id, merchant_id, actor_type, "SECURITY_EVENT", {}, "MCP agent called submit_cart without agent_id", "FAILED")
            return _err("agent_id and agent_auth are required", code="MISSING_AGENT_ID")
    else:
        signed_args = {"skus": skus, "quantities": quantities, "merchant_id": merchant_id, "agent_id": agent_id,
                       "session_id": session_id, "mandate_id": mandate_id}
        headers = {k.lower(): v for k, v in (agent_auth or {}).items()}
        res = agents.verify_signed_request("MCP", "/mcp/tools/submit_cart", canonical_json(signed_args), headers, agent_id)
        if res.ok:
            proof = res.proof
        else:
            log_event(session_id, merchant_id, actor_type, "SECURITY_EVENT", {"agent_id": agent_id, "code": res.code},
                      f"MCP agent authentication failed: {res.reason}", "FAILED" if enforce else "FLAGGED")
            if enforce:
                return _err(res.reason, code=res.code)

    # 2. Structural validation against the real catalog (never trust the caller's SKUs / prices)
    if quantities is not None and len(quantities) != len(skus):
        return _err("quantities must have the same length as skus")
    merged: Dict[str, int] = {}
    for idx, sku in enumerate(skus):
        merged[sku] = merged.get(sku, 0) + (quantities[idx] if quantities is not None else 1)
    cart_request = [{"sku": s, "quantity": q} for s, q in merged.items()]
    invalid = service.validate_cart_request(cart_request, merchant_id)
    if invalid:
        log_event(session_id, merchant_id, actor_type, "AGENT_OUTPUT_INVALID", {"raw_skus": skus}, invalid, "FAILED")
        return _err(invalid)
    cart_items = get_items_from_cart_request(cart_request)

    # 3. Same mandate -> capability -> gating -> audit -> order pipeline as /chat
    result = service.process_cart_proposal(
        cart_items=cart_items, merchant_id=merchant_id, session_id=session_id, actor_type=actor_type,
        agent_id=agent_id, mode="baseline", intent=None, mandate_id=mandate_id, agent_proof=proof)
    return json.dumps({
        "status": result.gating_state,
        "reason": result.gating_reason,
        "total_inr": sum(i["line_total"] for i in cart_items),
        "order_id": result.order_id or None,
        "payment_link": result.payment_link_url or None,
        "approval_id": result.approval_id or None,
        "step_up_required": result.step_up_required,
        "verifiable_receipt": (lifecycle.get_order(result.order_id) or {}).get("receipt_jws") if result.order_id else None,
        "decision_trace": result.decision_trace,
        "session_id": session_id,
    })


def get_order_status_impl(order_id: str, merchant_id: str, x_merchant_key: str) -> str:
    if not authenticate_merchant(merchant_id, x_merchant_key):
        return json.dumps({"error": "Unauthorized: Invalid Merchant Key"})
    o = lifecycle.get_order(order_id)
    if not o or o["merchant_id"] != merchant_id:      # tenant isolation
        return _err("Unknown order")
    return json.dumps({k: o[k] for k in ("order_id", "status", "amount_inr", "payment_id", "refund_status", "refunded_inr",
                                          "dispute_status", "created_at", "paid_at")})


def check_agent_standing_impl(agent_id: str) -> str:
    conn = get_connection()
    row = conn.execute("SELECT * FROM agent_passport WHERE agent_id = ?", (agent_id,)).fetchone()
    conn.close()
    out = {"agent_id": agent_id, "network_trust_score": row["network_trust_score"] if row else 50.0,
           "total_transactions": row["total_transactions"] if row else 0, **agents.get_agent_identity(agent_id)}
    return json.dumps(out)


def verify_receipt_impl(receipt: str, expected_order_id: str = "", expected_amount_inr: Optional[int] = None) -> str:
    from attestation import receipts
    v = receipts.verify_receipt(receipt, expected_order_id=expected_order_id or None, expected_amount_inr=expected_amount_inr)
    return json.dumps(v, default=str)


# ---- MCP registration (thin wrappers so the impls stay unit-testable) -------------------------
@mcp.tool()
def search_catalog(query: str, merchant_id: str, x_merchant_key: str) -> str:
    """Search a merchant's catalog. Requires merchant_id and the merchant's secret key."""
    return search_catalog_impl(query, merchant_id, x_merchant_key)


@mcp.tool()
def submit_cart(skus: List[str], merchant_id: str, x_merchant_key: str, agent_id: str = "",
                agent_auth: Optional[Dict[str, str]] = None, session_id: str = "", mandate_id: str = "",
                quantities: Optional[List[int]] = None) -> str:
    """
    Propose a cart. Returns APPROVED (with order id + payment link), PENDING_APPROVAL or BLOCKED, with reasons.
    agent_auth = headers from AgentSigner.sign_tool_call("submit_cart", {skus, quantities, merchant_id,
    agent_id, session_id, mandate_id}).
    """
    return submit_cart_impl(skus, merchant_id, x_merchant_key, agent_id, agent_auth, session_id, mandate_id, quantities)


@mcp.tool()
def get_order_status(order_id: str, merchant_id: str, x_merchant_key: str) -> str:
    """Lifecycle state of an order created through Ambit."""
    return get_order_status_impl(order_id, merchant_id, x_merchant_key)


@mcp.tool()
def check_agent_standing(agent_id: str) -> str:
    """Agentic Directory lookup: trust score and cryptographic identity status."""
    return check_agent_standing_impl(agent_id)


@mcp.tool()
def verify_receipt(receipt: str, expected_order_id: str = "", expected_amount_inr: Optional[int] = None) -> str:
    """Verify an Ambit verifiable-intent receipt (JWS). Optionally check it matches an order id / amount."""
    return verify_receipt_impl(receipt, expected_order_id, expected_amount_inr)


if __name__ == "__main__":
    print("Starting Ambit Guard MCP Server...")
    mcp.run()
