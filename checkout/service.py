# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
The single decision-and-execution pipeline.

HTTP `/chat`, the human approval queue and the MCP server all funnel through here, so
an agent gets *exactly the same policy* whichever surface it uses:

    mandate  ->  capability  ->  deterministic gating  ->  trust feedback  ->  audit
        ->  (APPROVED)  budget hold -> Razorpay order -> order record -> payment link
        ->  (PENDING)   approval queue
        ->  (BLOCKED)   reason logged, nothing created

Nothing in this module calls an LLM.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from audit.logger import (
    check_idempotency, create_pending_approval, get_agent_capabilities, get_connection,
    get_merchant_config, log_event,
)
from gating.limits import check_cart_limits
from identity import mandates
from notifications import service as notify
from payments import lifecycle, razorpay_client
from principals import service as principals
from trust.ledger import update_trust_ledger


@dataclass
class CheckoutResult:
    gating_state: str = "BLOCKED"          # APPROVED | PENDING_APPROVAL | BLOCKED
    gating_passed: bool = False
    gating_reason: str = ""
    decision_trace: List[str] = field(default_factory=list)
    cart_items: List[Dict[str, Any]] = field(default_factory=list)
    blocked_stage: str = ""                # MANDATE | CAPABILITY | GATING | BUDGET | PAYMENT
    payment_successful: bool = False
    payment_details: Dict[str, Any] = field(default_factory=dict)
    payment_error: str = ""
    payment_link_url: str = ""
    approval_id: str = ""
    order_id: str = ""
    mandate_id: str = ""
    liability_determination: Optional[str] = None
    step_up_required: bool = False         # buyer (not merchant) must approve with a one-time code


def validate_cart_request(cart_items_req: Any, merchant_id: str) -> Optional[str]:
    """
    Structural validation of a proposed cart against the merchant's REAL catalog.
    Returns an error string, or None when valid. The proposer (LLM or MCP client) is never trusted
    for SKU existence, purchasability, stock or quantity.
    """
    from agent.agent import load_catalog
    if not isinstance(cart_items_req, list):
        return "Malformed JSON schema from LLM."
    catalog = {i["id"]: i for i in load_catalog() if i["merchant_id"] == merchant_id}
    for req_item in cart_items_req:
        if not isinstance(req_item, dict):
            return "Cart item is not an object."
        sku, qty = req_item.get("sku"), req_item.get("quantity")
        if not isinstance(sku, str) or not isinstance(qty, int) or isinstance(qty, bool):
            return "Malformed sku or quantity in cart item."
        if qty <= 0:
            return f"Invalid negative/zero quantity {qty} for SKU {sku}."
        if sku not in catalog:
            return f"Invalid or hallucinated SKU detected: {sku}"
        item = catalog[sku]
        if not item.get("purchasable", True):
            return f"SKU {sku} is not purchasable."
        if qty > item.get("stock_quantity", 0):
            return f"Requested quantity {qty} for {sku} exceeds available stock ({item.get('stock_quantity', 0)})."
    return None


def get_or_create_transaction_token(session_id: str, cart_hash: str, merchant_id: str, amount_inr: int) -> str:
    """Single-use scoped token (becomes the Razorpay receipt); reused for legitimate retries."""
    from datetime import datetime, timedelta
    conn = get_connection()
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat()
    cursor.execute("SELECT token_id FROM transaction_tokens WHERE session_id = ? AND cart_hash = ? AND used = 0 AND expires_at > ?",
                   (session_id, cart_hash, now))
    row = cursor.fetchone()
    if row:
        token_id = row["token_id"]
    else:
        token_id = uuid.uuid4().hex
        expires_at = (datetime.utcnow() + timedelta(minutes=15)).isoformat()
        cursor.execute("INSERT INTO transaction_tokens (token_id, merchant_id, session_id, cart_hash, amount_inr, expires_at, used) VALUES (?, ?, ?, ?, ?, ?, 0)",
                       (token_id, merchant_id, session_id, cart_hash, amount_inr, expires_at))
        conn.commit()
    conn.close()
    return token_id


def _liability(actor_type: str, merchant_id: str, cart_items: List[Dict[str, Any]]) -> Optional[str]:
    if actor_type in ("ai_buyer", "mcp_agent"):
        cfg = get_merchant_config(merchant_id)
        floor = cfg.get("spend_cap_floor_inr", 0) if cfg else 0
        total = sum(i.get("line_total", 0) for i in cart_items)
        return "AGENT_TRUST_ESCALATED" if total > floor else "AGENT_WITHIN_MANDATE"
    if actor_type == "human":
        return "MERCHANT_CONFIGURATION"
    return None


def execute_payment(*, cart_items: List[Dict[str, Any]], merchant_id: str, session_id: str, agent_id: str,
                    actor_type: str, mandate_id: str, liability: Optional[str], approval_id: str = "",
                    log_actor: str = "") -> CheckoutResult:
    """
    Turns an approved cart into a Razorpay order, holding mandate budget first.
    Idempotent per (session, cart): a retry returns the existing order rather than a second one.
    """
    res = CheckoutResult(cart_items=cart_items, gating_state="APPROVED", gating_passed=True, mandate_id=mandate_id,
                         liability_determination=liability)
    total_inr = sum(i.get("price_inr", 0) for i in cart_items)
    token = get_or_create_transaction_token(session_id, lifecycle.cart_hash(session_id, cart_items), merchant_id, total_inr)
    actor = log_actor or actor_type

    # Retry of an already-created order -> return it, never create (or reserve) twice.
    existing = lifecycle.get_order_by_receipt(token)
    if existing:
        res.order_id = existing["order_id"]
        res.payment_successful = True
        res.payment_link_url = f"{razorpay_client.api_base()}/pay?order_id={existing['order_id']}" if not existing["simulated"] \
            else f"{razorpay_client.api_base()}/mock_checkout?id={existing['order_id']}"
        res.payment_details = {"id": existing["order_id"], "short_url": res.payment_link_url, "status": existing["status"].lower()}
        return res
    idem = check_idempotency(token)   # legacy (pre-orders-table) logs
    if idem:
        res.payment_successful = idem["status"] == "SUCCESS"
        res.payment_details = idem.get("payment_link", {}) or {}
        res.payment_link_url = res.payment_details.get("short_url", "")
        return res

    # 1. Hold budget on the mandate (atomic) BEFORE touching the payment rail.
    reserved = False
    if mandate_id:
        ok, why = mandates.reserve_budget(mandate_id, total_inr)
        if not ok:
            res.gating_state, res.gating_passed, res.blocked_stage = "BLOCKED", False, "BUDGET"
            res.gating_reason = res.payment_error = why
            res.decision_trace = [f"[FAIL] Mandate budget: {why}"]
            log_event(session_id, merchant_id, actor, "MANDATE_VIOLATION", {"mandate_id": mandate_id, "amount_inr": total_inr}, why, "BLOCKED")
            return res
        reserved = True

    # 2. Razorpay order, tagged with the authorisation that allowed it.
    notes = {"ambit_agent_id": agent_id or "human", "ambit_mandate_id": mandate_id or "none",
             "ambit_session": session_id[:60], "ambit_liability": liability or "n/a"}
    success, order, error = razorpay_client.create_order(total_inr, token, notes)
    if not success:
        if reserved:
            mandates.release_budget(mandate_id, total_inr)
        res.gating_passed = res.payment_successful = False
        res.blocked_stage, res.payment_error = "PAYMENT", error
        log_event(session_id, merchant_id, actor, "PAYMENT_ATTEMPT",
                  {"receipt_id": token, "amount_inr": total_inr, "payment_link": {}}, error, "FAILED")
        return res

    # Mocked / patched clients may return a link without a stable id: fall back to the token.
    order_id = order.get("id") or f"order_{token[:14]}"
    lifecycle.create_order_record(
        order_id=order_id, merchant_id=merchant_id, session_id=session_id, agent_id=agent_id, actor_type=actor_type,
        mandate_id=mandate_id, amount_inr=total_inr, receipt=token, simulated=bool(order.get("simulated")),
        cart_items=cart_items, approval_id=approval_id, liability=liability, budget_reserved=reserved)

    res.order_id, res.payment_successful, res.payment_details = order_id, True, order
    res.payment_link_url = order.get("short_url", "")
    _issue_receipt_and_notify(order_id, agent_id)
    log_event(session_id, merchant_id, actor, "PAYMENT_ATTEMPT",
              {"receipt_id": token, "amount_inr": total_inr, "order_id": order_id, "mandate_id": mandate_id or None,
               "payment_link": order},
              ("[SIMULATED] " if order.get("simulated") else "") + f"Order {order_id} created: {res.payment_link_url}",
              "SUCCESS")
    return res


def _issue_receipt_and_notify(order_id: str, agent_id: str) -> None:
    """Verifiable-intent receipt + order events. Best effort: never allowed to fail a payment."""
    try:
        from attestation import receipts
        receipts.issue_for_order(order_id)
    except Exception as e:
        print(f"[receipts] could not issue receipt for {order_id}: {e}")
    try:
        order = lifecycle.get_order(order_id)
        if order:
            notify.notify_order_parties(order, "ORDER_CREATED", f"Order {order_id} created for ₹{order['amount_inr']}",
                                        {"liability": order.get("liability_determination")})
            _warn_if_budget_low(order)
    except Exception as e:
        print(f"[notifications] order event failed: {e}")


def _warn_if_budget_low(order: Dict[str, Any]) -> None:
    mid = order.get("mandate_id")
    m = mandates.get_mandate(mid) if mid else {}
    if m and m.get("budget_inr") and m.get("remaining_budget_inr") is not None \
            and m["remaining_budget_inr"] <= 0.2 * m["budget_inr"]:
        notify.notify_principal(m.get("principal_id"), "BUDGET_LOW",
                                f"Agent {order['agent_id']} has used {100 - int(100 * m['remaining_budget_inr'] / m['budget_inr'])}% of its budget",
                                {"mandate_id": mid, "remaining_inr": m["remaining_budget_inr"], "budget_inr": m["budget_inr"]})


def _notify_blocked(res: "CheckoutResult", merchant_id: str, agent_id: str, cart_items: List[Dict[str, Any]]) -> None:
    pid = mandates.mandate_principal(res.mandate_id)
    if pid and agent_id:
        notify.notify_principal(pid, "AGENT_PURCHASE_BLOCKED", f"Blocked: {agent_id} tried to buy ₹{sum(i.get('line_total', 0) for i in cart_items)}",
                                {"agent_id": agent_id, "merchant_id": merchant_id, "stage": res.blocked_stage, "reason": res.gating_reason[:300]})


def process_cart_proposal(*, cart_items: List[Dict[str, Any]], merchant_id: str, session_id: str, actor_type: str,
                          agent_id: str = "", mode: str = "upsell", intent: Optional[Dict[str, Any]] = None,
                          mandate_id: str = "", agent_proof: Optional[Dict[str, Any]] = None,
                          llm_latency_ms: int = 0) -> CheckoutResult:
    start = time.time()
    lifecycle.expire_stale_orders()     # stale holds must never block a live buyer
    res = CheckoutResult(cart_items=cart_items)

    # 1. Mandate (signed delegation, budget)
    if cart_items and agent_id:
        ok, reason, used_mandate = mandates.resolve_mandate(agent_id, merchant_id, mandate_id, cart_items)
        res.mandate_id = used_mandate
        if not ok:
            log_event(session_id, merchant_id, actor_type, "MANDATE_VIOLATION",
                      {"cart": cart_items, "agent_id": agent_id, "mandate_id": used_mandate or mandate_id}, reason, "BLOCKED")
            res.blocked_stage, res.gating_reason, res.payment_error = "MANDATE", reason, reason
            res.decision_trace = [f"[FAIL] Mandate Violation: {reason}"]
            _notify_blocked(res, merchant_id, agent_id, cart_items)
            return res

    # 2. Capability
    if agent_id and cart_items:
        cfg = get_merchant_config(merchant_id)
        if cfg and cfg.get("capability_restriction_enabled"):
            caps = get_agent_capabilities(agent_id)
            if "CAN_PURCHASE" not in caps:
                reason = "Agent capability CAN_PURCHASE is missing or restricted."
                log_event(session_id, merchant_id, actor_type, "CAPABILITY_VIOLATION",
                          {"agent_id": agent_id, "capabilities": caps}, reason, "BLOCKED")
                res.blocked_stage, res.gating_reason, res.payment_error = "CAPABILITY", reason, reason
                res.decision_trace = [f"[FAIL] Capability Violation: {reason}"]
                return res

    # 3. Deterministic gating
    g_start = time.time()
    state, reason, trace = check_cart_limits(cart_items, merchant_id=merchant_id, session_id=session_id,
                                             agent_id=agent_id, intent=intent, mode=mode)
    gating_latency_ms = int((time.time() - g_start) * 1000)
    res.gating_state, res.gating_reason, res.decision_trace = state, reason, trace
    res.gating_passed = state == "APPROVED"
    if state == "BLOCKED":
        res.blocked_stage = "GATING"

    # 3b. Buyer step-up: the mandate's policy may require the *buyer's* own approval above a threshold
    total_inr = sum(i.get("line_total", 0) for i in cart_items)
    if state == "APPROVED" and agent_id and cart_items:
        threshold = mandates.step_up_threshold(res.mandate_id)
        principal_id = mandates.mandate_principal(res.mandate_id)
        if threshold and principal_id and total_inr > threshold:
            state = res.gating_state = "PENDING_APPROVAL"
            res.gating_passed, res.step_up_required = False, True
            trace = res.decision_trace = trace + [f"[WARN] Step-up: cart ₹{total_inr} exceeds the buyer's approval threshold ₹{threshold}; "
                                                 f"buyer confirmation (OTP) required"]
            reason = res.gating_reason = f"cart ₹{total_inr} is above the buyer's ₹{threshold} approval threshold."
    if state == "BLOCKED":
        _notify_blocked(res, merchant_id, agent_id, cart_items)

    # 4. Trust feedback (gate outcome; settlement/dispute outcomes arrive later via webhooks)
    if agent_id and state != "PENDING_APPROVAL":
        update_trust_ledger(agent_id, merchant_id, "CLEAN" if state == "APPROVED" else "BLOCKED")

    liability = _liability(actor_type, merchant_id, cart_items) if state == "APPROVED" else None
    res.liability_determination = liability

    # 5. Audit (hash-chained). Includes the agent's signature proof => dispute-grade evidence.
    log_event(
        session_id=session_id, merchant_id=merchant_id, actor_type=actor_type, event_type="GATING_CHECK",
        details={
            "cart": cart_items, "gating_state": state, "decision_trace": trace,
            "agent_id": agent_id or None, "mandate_id": res.mandate_id or None, "intent": intent or {},
            "agent_proof": agent_proof or None,
            "metrics": {"total_latency_ms": int((time.time() - start) * 1000),
                        "llm_latency_ms": llm_latency_ms, "gating_latency_ms": gating_latency_ms},
        },
        reason=reason, status=state, liability_determination=liability,
    )

    if state == "PENDING_APPROVAL" and res.step_up_required:
        approval_id = f"appr_{uuid.uuid4().hex[:12]}"
        principals.open_step_up(approval_id=approval_id, session_id=session_id, merchant_id=merchant_id, agent_id=agent_id,
                                cart_items=cart_items, total_inr=total_inr, mandate_id=res.mandate_id,
                                principal_id=mandates.mandate_principal(res.mandate_id), agent_proof=agent_proof)
        res.approval_id = approval_id
        res.gating_reason = f"Buyer approval required: {reason}"
        res.payment_error = "This purchase needs the buyer's approval. A one-time code was sent to the buyer."
        res.payment_link_url = f"/principals/{mandates.mandate_principal(res.mandate_id)}/approvals/{approval_id}/decide"
        return res

    if state == "PENDING_APPROVAL":
        approval_id = f"appr_{uuid.uuid4().hex[:12]}"
        create_pending_approval(approval_id, session_id, merchant_id, agent_id or "", cart_items, total_inr)
        conn = get_connection()
        conn.execute("UPDATE pending_approvals SET mandate_id=?, agent_proof=? WHERE approval_id=?",
                     (res.mandate_id or None, json.dumps(agent_proof) if agent_proof else None, approval_id))
        conn.commit()
        conn.close()
        res.approval_id = approval_id
        res.gating_reason = f"Manager review required due to risk factors: {', '.join(trace)}"
        res.payment_error = "This cart requires manager approval. A request has been routed to the admin dashboard."
        res.payment_link_url = f"/admin/approve/{approval_id}"
        return res

    if state == "APPROVED" and cart_items:
        paid = execute_payment(cart_items=cart_items, merchant_id=merchant_id, session_id=session_id, agent_id=agent_id,
                               actor_type=actor_type, mandate_id=res.mandate_id, liability=liability)
        # keep gating trace / reason from above, take payment outcome from `paid`
        res.payment_successful, res.payment_details = paid.payment_successful, paid.payment_details
        res.payment_error, res.payment_link_url, res.order_id = paid.payment_error, paid.payment_link_url, paid.order_id
        if paid.blocked_stage == "BUDGET":      # lost a race for the last of the budget
            res.gating_state, res.gating_passed, res.blocked_stage = "BLOCKED", False, "BUDGET"
            res.gating_reason = paid.gating_reason
            res.decision_trace = trace + paid.decision_trace
    elif state == "APPROVED":
        res.payment_error = "Cart is empty, skipping payment."
    return res
