# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Reconciliation: does Razorpay's ledger agree with Ambit's?

Webhooks are the primary channel, but they are *at-least-once, unordered, and can be missed entirely*
(Razorpay retries for 24h, then gives up; our server can be down; a deploy can drop events).  Every payments
team therefore runs a periodic reconciliation that compares the provider's records with its own.  The cost of
getting this wrong is concrete: a captured payment Ambit never learned about means a mandate budget that is
still "held" for money that has already moved, and an order the merchant never ships (or ships twice).

Findings (all deterministic):

  MISSED_CAPTURE       provider says captured, order is not PAID            -> auto-healable (synthetic webhook)
  AMOUNT_MISMATCH      captured amount != order amount                      -> CRITICAL, manual
  DUPLICATE_CAPTURE    more than one captured payment on one order          -> HIGH, refund the extras
  REFUND_MISMATCH      provider refunded more than we recorded              -> auto-healable
  PAID_WITHOUT_CAPTURE order PAID locally, no captured payment at provider  -> CRITICAL (only when the export is
                                                                              declared complete for the window)
  UNKNOWN_AMBIT_PAYMENT payment tagged ambit_* in notes, order unknown here -> HIGH

Healing re-uses the real webhook state machine with a deterministic synthetic event id, so running it twice
(or racing a late real webhook) is harmless.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional

from audit.logger import get_connection, log_event
from payments import lifecycle

SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}


def _inr(paise: Any) -> int:
    return int(round((paise or 0) / 100))


def _finding(kind: str, severity: str, order_id: str, payment_id: Optional[str], detail: str, healed: bool = False,
             action: str = "") -> Dict[str, Any]:
    return {"type": kind, "severity": severity, "order_id": order_id, "payment_id": payment_id, "detail": detail,
            "healed": healed, "suggested_action": action}


def _heal_capture(order: Dict[str, Any], payment: Dict[str, Any]) -> bool:
    body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {**payment, "status": "captured"}}}}).encode()
    res = lifecycle.process_webhook(body, f"recon_{payment['id']}_captured")
    return res.get("status") in ("processed", "duplicate")


def _heal_refund(order: Dict[str, Any], payment: Dict[str, Any], diff_inr: int) -> bool:
    body = json.dumps({"event": "refund.processed", "payload": {
        "payment": {"entity": payment},
        "refund": {"entity": {"id": f"recon_rfnd_{payment['id']}_{order['refunded_inr'] + diff_inr}", "payment_id": payment["id"],
                              "amount": diff_inr * 100}}}}).encode()
    res = lifecycle.process_webhook(body, f"recon_{payment['id']}_refund_{order['refunded_inr'] + diff_inr}")
    return res.get("status") in ("processed", "duplicate")


def reconcile(provider_payments: List[Dict[str, Any]], *, auto_heal: bool = False, merchant_id: Optional[str] = None,
              export_is_complete_since: Optional[str] = None) -> Dict[str, Any]:
    """
    provider_payments: Razorpay payment entities (id, order_id, amount [paise], status, amount_refunded [paise], notes).
    export_is_complete_since: ISO timestamp. If given, the export is declared to contain *every* payment created
        after it, which enables the PAID_WITHOUT_CAPTURE check.
    """
    findings: List[Dict[str, Any]] = []
    by_order: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in provider_payments:
        if p.get("order_id"):
            by_order[p["order_id"]].append(p)

    checked_orders = set()
    for order_id, plist in by_order.items():
        order = lifecycle.get_order(order_id)
        if not order:
            tagged = [p for p in plist if any(str(k).startswith("ambit_") for k in (p.get("notes") or {}))]
            for p in tagged:
                findings.append(_finding("UNKNOWN_AMBIT_PAYMENT", "HIGH", order_id, p.get("id"),
                                         "Payment carries Ambit notes but no matching order exists locally.",
                                         action="Investigate: database restored from an old backup, or forged notes."))
            continue
        if merchant_id and order["merchant_id"] != merchant_id:
            continue
        checked_orders.add(order_id)
        captured = [p for p in plist if p.get("status") == "captured"]

        if len(captured) > 1:
            findings.append(_finding("DUPLICATE_CAPTURE", "HIGH", order_id, ",".join(p["id"] for p in captured),
                                     f"{len(captured)} captured payments for one order of ₹{order['amount_inr']}.",
                                     action="Refund all but one payment."))
        for p in captured[:1]:
            paid_inr = _inr(p.get("amount"))
            if paid_inr != order["amount_inr"]:
                findings.append(_finding("AMOUNT_MISMATCH", "CRITICAL", order_id, p["id"],
                                         f"Captured ₹{paid_inr} but the order is for ₹{order['amount_inr']}.",
                                         action="Hold fulfilment; refund the difference or investigate tampering."))
                continue          # never auto-heal an amount we do not agree with
            if order["status"] != "PAID":
                healed = _heal_capture(order, p) if auto_heal else False
                findings.append(_finding("MISSED_CAPTURE", "HIGH", order_id, p["id"],
                                         f"Razorpay shows captured, Ambit order is {order['status']} (webhook missed or delayed).",
                                         healed, "Applied synthetic payment.captured." if healed else "Re-run with auto_heal."))
            refunded = _inr(p.get("amount_refunded"))
            fresh = lifecycle.get_order(order_id)
            if refunded > fresh["refunded_inr"]:
                diff = refunded - fresh["refunded_inr"]
                healed = _heal_refund(fresh, p, diff) if auto_heal and fresh["status"] == "PAID" else False
                findings.append(_finding("REFUND_MISMATCH", "MEDIUM", order_id, p["id"],
                                         f"Provider refunded ₹{refunded}; Ambit recorded ₹{fresh['refunded_inr']}.",
                                         healed, "Applied synthetic refund.processed." if healed else "Re-run with auto_heal."))

    if export_is_complete_since:
        conn = get_connection()
        q = "SELECT order_id, amount_inr FROM orders WHERE status='PAID' AND simulated=0 AND created_at >= ?"
        params: List[Any] = [export_is_complete_since]
        if merchant_id:
            q += " AND merchant_id = ?"
            params.append(merchant_id)
        paid = conn.execute(q, params).fetchall()
        conn.close()
        for o in paid:
            plist = by_order.get(o["order_id"], [])
            if not any(p.get("status") == "captured" for p in plist):
                findings.append(_finding("PAID_WITHOUT_CAPTURE", "CRITICAL", o["order_id"], None,
                                         f"Ambit marked ₹{o['amount_inr']} PAID but the provider export shows no captured payment.",
                                         action="Do not ship. Confirm with Razorpay whether the payment was captured, refunded or failed."))

    findings.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], f["order_id"]))
    counts: Dict[str, int] = defaultdict(int)
    for f in findings:
        counts[f["type"]] += 1
    report = {
        "run_at": datetime.utcnow().isoformat() + "Z",
        "payments_examined": len(provider_payments), "orders_matched": len(checked_orders),
        "clean": not findings or all(f["healed"] for f in findings),
        "findings_total": len(findings), "findings_healed": sum(1 for f in findings if f["healed"]),
        "by_type": dict(counts), "findings": findings,
    }
    log_event("SYSTEM", merchant_id or "SYSTEM", "system", "RECONCILIATION",
              {k: report[k] for k in ("payments_examined", "orders_matched", "findings_total", "findings_healed", "by_type")},
              f"Reconciliation: {report['findings_total']} finding(s), {report['findings_healed']} healed.",
              "SUCCESS" if report["clean"] else "FLAGGED")
    return report
