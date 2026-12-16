# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Order & payment life-cycle: the missing half of "approve -> pay".

Why this exists
---------------
A gating decision of APPROVED only means "Ambit allowed an order to be created".
It does not mean money moved.  In production, what actually happens is decided by
Razorpay *webhooks*, and Razorpay's own docs warn that:

  * the same event may be delivered more than once (dedupe on `x-razorpay-event-id`),
  * events may arrive out of order (e.g. `payment.captured` before `payment.authorized`),
  * Standard Checkout orders move  created -> attempted -> paid.

This module therefore keeps a durable `orders` record per Razorpay order and applies
webhooks as an idempotent, monotonic state machine:

  status:          CREATED -> ATTEMPTED -> PAID            (never regresses)       | EXPIRED
  refund_status:   NONE -> PARTIAL -> FULL
  dispute_status:  NONE -> OPEN -> UNDER_REVIEW/ACTION_REQUIRED -> WON | LOST | CLOSED

and closes two feedback loops that a gate alone cannot:

  1. Mandate budget:  hold (on order creation) -> spent (on capture) | released (on expiry)
  2. Trust:           a payment the issuing bank *disputes* lowers the agent's passport
                      (and a won dispute restores it) - reputation follows real outcomes.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from audit.logger import get_connection, log_event
from identity import mandates
from payments import razorpay_client
from trust.ledger import apply_dispute_trust_level

STATUS_RANK = {"CREATED": 0, "ATTEMPTED": 1, "PAID": 2}
# Money truth beats our bookkeeping: a capture that lands after we expired the order still wins.
LATE_PAYABLE = ("EXPIRED",)
DISPUTE_RANK = {"NONE": 0, "OPEN": 1, "UNDER_REVIEW": 2, "ACTION_REQUIRED": 2, "WON": 3, "LOST": 3, "CLOSED": 3}
DISPUTE_EVENT_STATUS = {
    "payment.dispute.created": "OPEN",
    "payment.dispute.under_review": "UNDER_REVIEW",
    "payment.dispute.action_required": "ACTION_REQUIRED",
    "payment.dispute.won": "WON",
    "payment.dispute.lost": "LOST",
    "payment.dispute.closed": "CLOSED",
}
HANDLED_EVENTS = {
    "payment.authorized", "payment.captured", "payment.failed", "order.paid",
    "refund.created", "refund.processed", "payment_link.paid",
    *DISPUTE_EVENT_STATUS.keys(),
}


def _now() -> str:
    return datetime.utcnow().isoformat()


def stale_order_minutes() -> int:
    try:
        return int(os.environ.get("AMBIT_ORDER_TTL_MINUTES", "30"))
    except ValueError:
        return 30


def cart_hash(session_id: str, cart_items: List[Dict[str, Any]]) -> str:
    """
    Stable identity of a cart. Includes quantity and amount: the previous hash only
    covered SKUs, so ordering 1 vs 3 of the same SKU produced the same idempotency key
    and could return a payment link for the wrong amount.
    """
    lines = sorted(f"{i.get('id') or i.get('sku')}:{i.get('quantity', 1)}:{i.get('price_inr', i.get('line_total', 0))}"
                   for i in cart_items)
    return hashlib.sha256(f"{session_id}|{'|'.join(lines)}".encode()).hexdigest()[:40]


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------
def create_order_record(*, order_id: str, merchant_id: str, session_id: str, agent_id: str, actor_type: str,
                        mandate_id: str, amount_inr: int, receipt: str, simulated: bool,
                        cart_items: List[Dict[str, Any]], approval_id: str = "",
                        liability: Optional[str] = None, budget_reserved: bool = False) -> None:
    now = _now()
    conn = get_connection()
    conn.execute(
        """INSERT OR IGNORE INTO orders (order_id, merchant_id, session_id, agent_id, actor_type, mandate_id,
           approval_id, receipt, amount_inr, status, simulated, cart_json, budget_state, liability_determination,
           created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?, 'CREATED', ?,?,?,?,?,?)""",
        (order_id, merchant_id, session_id, agent_id or "", actor_type, mandate_id or None, approval_id or None,
         receipt, amount_inr, 1 if simulated else 0, json.dumps(cart_items),
         "RESERVED" if budget_reserved else "NONE", liability, now, now),
    )
    conn.commit()
    conn.close()


def _row_to_dict(row) -> Dict[str, Any]:
    return dict(row) if row else {}


def get_order(order_id: str) -> Dict[str, Any]:
    conn = get_connection()
    row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    conn.close()
    return _row_to_dict(row)


def get_order_by_payment(payment_id: str) -> Dict[str, Any]:
    conn = get_connection()
    row = conn.execute("SELECT * FROM orders WHERE payment_id = ?", (payment_id,)).fetchone()
    conn.close()
    return _row_to_dict(row)


def get_order_by_receipt(receipt: str) -> Dict[str, Any]:
    conn = get_connection()
    row = conn.execute("SELECT * FROM orders WHERE receipt = ? ORDER BY created_at DESC LIMIT 1", (receipt,)).fetchone()
    conn.close()
    return _row_to_dict(row)


def list_orders(merchant_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    conn = get_connection()
    if merchant_id:
        rows = conn.execute("SELECT * FROM orders WHERE merchant_id = ? ORDER BY created_at DESC LIMIT ?", (merchant_id, limit)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM orders ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d.pop("cart_json", None)
        out.append(d)
    return out


def expire_stale_orders(max_age_minutes: Optional[int] = None) -> int:
    """
    Orders that were never paid hold mandate budget forever unless something frees it.
    Expire them and release the hold. Safe to call repeatedly.
    """
    ttl = stale_order_minutes() if max_age_minutes is None else max_age_minutes
    cutoff = (datetime.utcnow() - timedelta(minutes=ttl)).isoformat()
    conn = get_connection()
    rows = conn.execute("SELECT order_id FROM orders WHERE status IN ('CREATED','ATTEMPTED') AND created_at < ?", (cutoff,)).fetchall()
    conn.close()
    expired = 0
    for r in rows:
        if _transition_to_expired(r["order_id"]):
            expired += 1
    return expired


def _transition_to_expired(order_id: str) -> bool:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("UPDATE orders SET status='EXPIRED', updated_at=? WHERE order_id=? AND status IN ('CREATED','ATTEMPTED')",
                (_now(), order_id))
    changed = cur.rowcount > 0
    conn.commit()
    conn.close()
    if changed:
        order = get_order(order_id)
        _release_if_held(order)
        log_event(order["session_id"], order["merchant_id"], "system", "ORDER_LIFECYCLE", {"order_id": order_id, "to": "EXPIRED"},
                  "Order expired unpaid; mandate hold released.", "INFO")
    return changed


def _release_if_held(order: Dict[str, Any]) -> None:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("UPDATE orders SET budget_state='RELEASED' WHERE order_id=? AND budget_state='RESERVED'", (order["order_id"],))
    won = cur.rowcount > 0
    conn.commit()
    conn.close()
    if won:
        mandates.release_budget(order.get("mandate_id") or "", order["amount_inr"])


def _settle_late_capture(order: Dict[str, Any]) -> bool:
    """Payment captured after the order (and its budget hold) had already expired."""
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("UPDATE orders SET budget_state='SETTLED' WHERE order_id=? AND budget_state='RELEASED'", (order["order_id"],))
    won = cur.rowcount > 0
    conn.commit()
    conn.close()
    if won:
        mandates.record_spend_without_hold(order.get("mandate_id") or "", order["amount_inr"])
    return won


def _settle_if_held(order: Dict[str, Any]) -> None:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("UPDATE orders SET budget_state='SETTLED' WHERE order_id=? AND budget_state='RESERVED'", (order["order_id"],))
    won = cur.rowcount > 0
    conn.commit()
    conn.close()
    if won:
        mandates.settle_budget(order.get("mandate_id") or "", order["amount_inr"])


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------
def derive_event_id(header_event_id: Optional[str], raw_body: bytes) -> str:
    """Razorpay sends a unique x-razorpay-event-id; fall back to a body hash if it is absent."""
    return header_event_id or "body_" + hashlib.sha256(raw_body).hexdigest()


def _entity(payload: Dict[str, Any], name: str) -> Dict[str, Any]:
    return ((payload.get("payload") or {}).get(name) or {}).get("entity") or {}


def _locate_order(event: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    payment, order_e, refund = _entity(payload, "payment"), _entity(payload, "order"), _entity(payload, "refund")
    link = _entity(payload, "payment_link")
    for oid in (payment.get("order_id"), order_e.get("id"), link.get("order_id")):
        if oid:
            o = get_order(oid)
            if o:
                return o
    for pid in (payment.get("id"), refund.get("payment_id"), _entity(payload, "dispute").get("payment_id")):
        if pid:
            o = get_order_by_payment(pid)
            if o:
                return o
    if link.get("receipt"):
        return get_order_by_receipt(link["receipt"])
    return {}


def is_processed(event_id: str) -> bool:
    conn = get_connection()
    row = conn.execute("SELECT outcome FROM webhook_events WHERE event_id = ?", (event_id,)).fetchone()
    conn.close()
    return bool(row and row["outcome"] != "RECEIVED")


def list_webhook_events(limit: int = 100) -> List[Dict[str, Any]]:
    conn = get_connection()
    rows = conn.execute("SELECT * FROM webhook_events ORDER BY received_at DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def process_webhook(raw_body: bytes, header_event_id: Optional[str]) -> Dict[str, Any]:
    """
    Applies a (signature-verified) Razorpay webhook. Never raises for business-level
    oddities (unknown order, duplicate, unsupported event): Razorpay retries any non-2xx
    for up to 24h, so those must be acknowledged, not rejected.
    """
    payload = json.loads(raw_body or b"{}")
    event = payload.get("event", "")
    event_id = derive_event_id(header_event_id, raw_body)

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT outcome FROM webhook_events WHERE event_id = ?", (event_id,))
    prior = cur.fetchone()
    if prior and prior["outcome"] != "RECEIVED":
        conn.close()
        return {"status": "duplicate", "event_id": event_id, "event": event}
    if not prior:
        cur.execute("INSERT INTO webhook_events (event_id, event_type, received_at, outcome) VALUES (?,?,?, 'RECEIVED')",
                    (event_id, event, _now()))
        conn.commit()
    conn.close()

    if event not in HANDLED_EVENTS:
        return _finish(event_id, event, "", "IGNORED", f"unsupported event {event}")

    order = _locate_order(event, payload)
    if not order:
        # Not ours (or arrived before we persisted the order). Ack, keep for audit.
        return _finish(event_id, event, "", "UNKNOWN_ORDER", "no matching Ambit order")

    payment = _entity(payload, "payment")
    effects: List[str] = []

    if event == "payment.authorized":
        effects += _mark_attempted(order, payment)
    elif event == "payment.failed":
        effects += _record_failure(order, payment)
    elif event in ("payment.captured", "order.paid", "payment_link.paid"):
        effects += _mark_paid(order, payment)
    elif event in ("refund.created", "refund.processed"):
        effects += _record_refund(order, _entity(payload, "refund"), event)
    elif event in DISPUTE_EVENT_STATUS:
        effects += _apply_dispute(order, DISPUTE_EVENT_STATUS[event], _entity(payload, "dispute"), event)

    result = _finish(event_id, event, order["order_id"], "PROCESSED", ", ".join(effects) or "no state change")
    result["effects"] = effects
    result["order_id"] = order["order_id"]
    return result


def _finish(event_id: str, event: str, order_id: str, outcome: str, detail: str) -> Dict[str, Any]:
    conn = get_connection()
    conn.execute("UPDATE webhook_events SET outcome=?, order_id=?, detail=? WHERE event_id=?", (outcome, order_id or None, detail, event_id))
    conn.commit()
    conn.close()
    log_event("SYSTEM", "SYSTEM", "system", "WEBHOOK_EVENT",
              {"event_id": event_id, "event": event, "order_id": order_id, "outcome": outcome},
              f"Razorpay webhook {event}: {outcome} ({detail})", "SUCCESS" if outcome == "PROCESSED" else "INFO")
    return {"status": outcome.lower(), "event_id": event_id, "event": event, "detail": detail}


def _bump_status(order_id: str, new_status: str, payment: Dict[str, Any]) -> bool:
    """Monotonic transition: only moves forward in STATUS_RANK. Returns True if it moved."""
    rank = STATUS_RANK[new_status]
    allowed_from = [s for s, r in STATUS_RANK.items() if r < rank]
    if new_status == "PAID":
        allowed_from += list(LATE_PAYABLE)
    placeholders = ",".join("?" for _ in allowed_from)
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        f"""UPDATE orders SET status=?, payment_id=COALESCE(?, payment_id), payment_method=COALESCE(?, payment_method),
            updated_at=?, paid_at=CASE WHEN ?='PAID' THEN ? ELSE paid_at END
            WHERE order_id=? AND status IN ({placeholders})""",
        (new_status, payment.get("id"), payment.get("method"), _now(), new_status, _now(), order_id, *allowed_from),
    )
    moved = cur.rowcount > 0
    if not moved and payment.get("id"):   # late event: still remember the payment id
        cur.execute("UPDATE orders SET payment_id=COALESCE(payment_id, ?), payment_method=COALESCE(payment_method, ?) WHERE order_id=?",
                    (payment.get("id"), payment.get("method"), order_id))
    conn.commit()
    conn.close()
    return moved


def _mark_attempted(order, payment) -> List[str]:
    return [f"{order['status']}->ATTEMPTED"] if _bump_status(order["order_id"], "ATTEMPTED", payment) else ["late/duplicate (no regress)"]


def _record_failure(order, payment) -> List[str]:
    conn = get_connection()
    conn.execute("UPDATE orders SET failed_attempts=failed_attempts+1, last_error=?, updated_at=? WHERE order_id=?",
                 (payment.get("error_description") or payment.get("error_reason") or "payment failed", _now(), order["order_id"]))
    conn.commit()
    conn.close()
    _bump_status(order["order_id"], "ATTEMPTED", payment)
    return ["failed attempt recorded (order stays payable; hold kept until expiry)"]


def _mark_paid(order, payment) -> List[str]:
    if not _bump_status(order["order_id"], "PAID", payment):
        return ["already PAID (idempotent)"]
    fresh = get_order(order["order_id"])
    _settle_if_held(fresh)
    late = _settle_late_capture(fresh)
    log_event(order["session_id"], order["merchant_id"], "system", "ORDER_LIFECYCLE",
              {"order_id": order["order_id"], "payment_id": fresh.get("payment_id"), "to": "PAID", "amount_inr": order["amount_inr"],
               "mandate_id": order.get("mandate_id")},
              "Payment captured; mandate budget settled.", "SUCCESS")
    _safe_notify(fresh, "PAYMENT_CAPTURED", f"₹{order['amount_inr']} captured for order {order['order_id']}")
    return ["->PAID", "mandate budget settled" + (" (late capture after hold expiry)" if late else "")]


def _record_refund(order, refund, event) -> List[str]:
    amount_inr = int(round((refund.get("amount") or 0) / 100))
    if event == "refund.created" or amount_inr <= 0:
        return ["refund noted"]
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT amount_inr, refunded_inr FROM orders WHERE order_id=?", (order["order_id"],))
    row = cur.fetchone()
    new_total = min(row["amount_inr"], row["refunded_inr"] + amount_inr)
    status = "FULL" if new_total >= row["amount_inr"] else "PARTIAL"
    cur.execute("UPDATE orders SET refunded_inr=?, refund_status=?, updated_at=? WHERE order_id=?",
                (new_total, status, _now(), order["order_id"]))
    conn.commit()
    conn.close()
    return [f"refund_status={status} (₹{new_total} of ₹{row['amount_inr']})"]


def _apply_dispute(order, new_status: str, dispute: Dict[str, Any], event: str) -> List[str]:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT dispute_status, dispute_trust_level, agent_id, merchant_id FROM orders WHERE order_id=?", (order["order_id"],))
    row = cur.fetchone()
    current = row["dispute_status"]
    # Out-of-order tolerance: CLOSED must not overwrite WON/LOST; nothing moves backwards.
    effective = current
    if DISPUTE_RANK[new_status] > DISPUTE_RANK[current] and not (new_status == "CLOSED" and current in ("WON", "LOST")):
        effective = new_status
    desired_level = {"NONE": 0, "OPEN": 1, "UNDER_REVIEW": 1, "ACTION_REQUIRED": 1, "CLOSED": 1, "LOST": 2, "WON": 0}[effective]
    cur.execute(
        """UPDATE orders SET dispute_status=?, dispute_id=COALESCE(?, dispute_id),
           dispute_amount_inr=CASE WHEN ?>0 THEN ? ELSE dispute_amount_inr END,
           dispute_reason_code=COALESCE(?, dispute_reason_code), dispute_respond_by=COALESCE(?, dispute_respond_by),
           dispute_trust_level=?, updated_at=? WHERE order_id=?""",
        (effective, dispute.get("id"), int(dispute.get("amount") or 0), int(round((dispute.get("amount") or 0) / 100)),
         dispute.get("reason_code"), dispute.get("respond_by"), desired_level, _now(), order["order_id"]),
    )
    conn.commit()
    conn.close()

    effects = [f"dispute_status={effective}"]
    if row["agent_id"] and desired_level != row["dispute_trust_level"]:
        apply_dispute_trust_level(row["agent_id"], row["merchant_id"], row["dispute_trust_level"], desired_level)
        effects.append(f"agent trust level {row['dispute_trust_level']}->{desired_level}")
        log_event(order["session_id"], order["merchant_id"], "system", "TRUST_FEEDBACK",
                  {"agent_id": row["agent_id"], "order_id": order["order_id"], "dispute_id": dispute.get("id"),
                   "dispute_status": effective, "reason_code": dispute.get("reason_code")},
                  f"Dispute {effective}: agent passport adjusted.", "FLAGGED" if desired_level else "INFO")
    if effective != current:
        fresh = get_order(order["order_id"])
        _safe_notify(fresh, "DISPUTE_UPDATED", f"Dispute {effective} on order {order['order_id']}",
                     {"dispute_id": dispute.get("id"), "dispute_status": effective, "reason_code": dispute.get("reason_code")})
    if effective == "LOST" and row["agent_id"]:
        effects += _circuit_breaker(row["agent_id"], order)
    return effects


def auto_suspend_threshold() -> int:
    """Lost disputes after which an agent is suspended automatically (0 disables the breaker)."""
    try:
        return int(os.environ.get("AMBIT_AUTO_SUSPEND_LOST_DISPUTES", "2"))
    except ValueError:
        return 2


def _circuit_breaker(agent_id: str, order: Dict[str, Any]) -> List[str]:
    """
    Card networks monitor dispute ratios per merchant and punish outliers.  The merchant-side equivalent for
    agents: stop paying for an agent that keeps losing disputes, without waiting for a human to notice.
    """
    limit = auto_suspend_threshold()
    if limit <= 0:
        return []
    conn = get_connection()
    lost = conn.execute("SELECT COUNT(*) AS n FROM orders WHERE agent_id = ? AND dispute_status = 'LOST'", (agent_id,)).fetchone()["n"]
    conn.close()
    if lost < limit:
        return []
    from identity import agents
    if agents.set_agent_status(agent_id, "SUSPENDED", f"circuit breaker: {lost} lost disputes") == 0:
        return [f"circuit breaker tripped ({lost} lost disputes) but agent has no registered key to suspend"]
    log_event(order["session_id"], order["merchant_id"], "system", "CIRCUIT_BREAKER",
              {"agent_id": agent_id, "lost_disputes": lost, "threshold": limit},
              f"Agent auto-suspended after {lost} lost disputes.", "BLOCKED")
    _safe_notify(order, "AGENT_AUTO_SUSPENDED", f"Agent {agent_id} auto-suspended after {lost} lost disputes", {"lost_disputes": lost})
    return [f"agent {agent_id} auto-suspended ({lost} lost disputes)"]


def _safe_notify(order: Dict[str, Any], kind: str, title: str, extra: Optional[Dict[str, Any]] = None) -> None:
    try:
        from notifications import service as notify
        notify.notify_order_parties(order, kind, title, extra)
    except Exception as e:       # a notification problem must never corrupt payment state
        print(f"[notifications] {kind} failed: {e}")


# ---------------------------------------------------------------------------
# Client-side callback verification & refunds
# ---------------------------------------------------------------------------
def confirm_checkout_callback(order_id: str, payment_id: str, signature: str) -> Dict[str, Any]:
    """
    Verifies the Standard Checkout handler response. This only proves the *browser* got a
    genuine payment id for this order; capture is still confirmed by webhook.
    """
    order = get_order(order_id)
    if not order:
        return {"verified": False, "reason": "Unknown order"}
    if order["simulated"]:
        return {"verified": False, "reason": "Simulated orders have no Razorpay signature"}
    ok = razorpay_client.verify_payment_signature(order_id, payment_id, signature)
    if ok:
        _bump_status(order_id, "ATTEMPTED", {"id": payment_id})
    else:
        log_event(order["session_id"], order["merchant_id"], "system", "SECURITY_EVENT",
                  {"order_id": order_id, "payment_id": payment_id}, "Invalid Razorpay checkout signature", "FAILED")
    return {"verified": ok, "order_id": order_id, "payment_id": payment_id,
            "note": "Signature valid; final status arrives via webhook." if ok else "Signature mismatch."}


def refund_order(order_id: str, amount_inr: Optional[int] = None, reason: str = "") -> Dict[str, Any]:
    order = get_order(order_id)
    if not order:
        return {"ok": False, "error": "Unknown order"}
    if order["status"] != "PAID" or not order.get("payment_id"):
        return {"ok": False, "error": "Only PAID orders with a payment id can be refunded"}
    refundable = order["amount_inr"] - order["refunded_inr"]
    amount = refundable if amount_inr is None else amount_inr
    if amount <= 0 or amount > refundable:
        return {"ok": False, "error": f"Refund must be between 1 and {refundable}"}
    ok, refund, err = razorpay_client.create_refund(order["payment_id"], amount,
                                                     {"ambit_order": order_id, "reason": reason[:200]})
    if not ok:
        return {"ok": False, "error": err}
    # Simulated refunds settle immediately; real ones are confirmed by refund.processed.
    if refund.get("simulated"):
        _record_refund(order, {"amount": amount * 100}, "refund.processed")
    log_event(order["session_id"], order["merchant_id"], "admin", "REFUND_INITIATED",
              {"order_id": order_id, "payment_id": order["payment_id"], "amount_inr": amount, "refund_id": refund.get("id")},
              reason or "Admin refund", "SUCCESS")
    return {"ok": True, "refund": refund, "amount_inr": amount}
