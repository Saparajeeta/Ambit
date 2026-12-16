# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Dispute Evidence Pack - "I never asked my AI to buy that."

The new dispute the agentic era creates
---------------------------------------
When a customer's issuing bank raises a chargeback (Razorpay: `payment.dispute.created`),
the merchant has until `respond_by` to contest with evidence - Razorpay's evidence object
has slots such as `summary`, `explanation_letter`, `customer_communication`,
`access_activity_log` and `others`.  For an AI-agent purchase the questions a bank (or
Razorpay's disputes team) will ask are new:

    Who/what placed this order?  Was it authorised?  By whom, up to how much?  Did the
    purchase match what the customer actually asked for?  Can you prove the records weren't
    edited after the fact?

Ambit already records every one of those answers deterministically.  This module assembles
them into one signed, machine-verifiable bundle plus a human-readable explanation letter, and
tells the merchant - honestly - whether the evidence is strong enough to be worth contesting.

It does NOT predict the bank's decision. It scores *evidence completeness*, which is the part
the merchant controls.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from audit.logger import get_pending_approval, get_connection, verify_audit_integrity
from identity import mandates
from identity.agents import get_agent_identity, reverify_proof
from payments import lifecycle

PACK_VERSION = "ambit-evidence-v1"


# ---------------------------------------------------------------------------
# Seal (tamper evidence for the pack itself)
# ---------------------------------------------------------------------------
def _seal_key() -> bytes:
    base = os.environ.get("MANDATE_SECRET_KEY", "")
    if not base:
        raise RuntimeError("MANDATE_SECRET_KEY is not configured")
    return hmac.new(base.encode(), b"ambit-evidence-seal-v1", hashlib.sha256).digest()


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str).encode()


def seal_pack(body: Dict[str, Any]) -> str:
    return hmac.new(_seal_key(), _canonical(body), hashlib.sha256).hexdigest()


def verify_pack(pack: Dict[str, Any]) -> Dict[str, Any]:
    body, seal = pack.get("body"), pack.get("seal", "")
    if not isinstance(body, dict) or not seal:
        return {"valid": False, "reason": "Malformed pack"}
    ok = hmac.compare_digest(seal_pack(body), seal)
    return {"valid": ok, "reason": "" if ok else "Seal mismatch - the pack was modified after it was issued."}


# ---------------------------------------------------------------------------
# Gathering
# ---------------------------------------------------------------------------
def _entry_hash_ok(row) -> bool:
    liability = row["liability_determination"] if "liability_determination" in row.keys() and row["liability_determination"] else ""
    h = hashlib.sha256(
        f"{row['prev_hash']}{row['timestamp']}{row['session_id']}{row['merchant_id']}{row['actor_type']}{row['event_type']}"
        f"{row['details']}{row['reason']}{row['status']}{row['pii_hash']}{liability}".encode()).hexdigest()
    return h == row["entry_hash"]


def _fetch_events(session_id: str, order_id: str) -> List[Dict[str, Any]]:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM logs WHERE session_id = ? OR details LIKE ? ORDER BY id ASC", (session_id, f'%{order_id}%'))
    rows = cur.fetchall()
    conn.close()
    events = []
    for r in rows:
        try:
            details = json.loads(r["details"]) if r["details"] else {}
        except json.JSONDecodeError:
            details = {}
        events.append({
            "log_id": r["id"], "timestamp": r["timestamp"], "event_type": r["event_type"], "status": r["status"],
            "reason": r["reason"], "actor_type": r["actor_type"], "details": details,
            "liability_determination": r["liability_determination"],
            "prev_hash": r["prev_hash"], "entry_hash": r["entry_hash"], "entry_hash_recomputes": _entry_hash_ok(r),
        })
    return events


def _chat(session_id: str) -> List[Dict[str, str]]:
    conn = get_connection()
    rows = conn.execute("SELECT timestamp, role, content FROM chat_history WHERE session_id = ? ORDER BY timestamp", (session_id,)).fetchall()
    conn.close()
    return [{"timestamp": r["timestamp"], "role": r["role"], "content": r["content"]} for r in rows]


def _find_order(ref: str) -> Dict[str, Any]:
    return lifecycle.get_order(ref) or lifecycle.get_order_by_payment(ref)


def _mandate_check(order: Dict[str, Any], cart: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not order.get("mandate_id"):
        return {"present": False}
    m = mandates.get_mandate(order["mandate_id"])
    if not m:
        return {"present": True, "found": False}
    version = m.get("sig_version") or 1
    sig_ok = hmac.compare_digest(mandates.sign_mandate(m, version), m["signature"])
    allowed = json.loads(m["allowed_categories"])
    total = sum(i.get("price_inr", i.get("line_total", 0)) for i in cart)
    within_cats = all(i.get("category") in allowed for i in cart)
    ordered_at = order["created_at"]
    in_window = m["issued_at"] <= ordered_at <= m["expires_at"]
    revoked_before = bool(m.get("revoked_at")) and m["revoked_at"] <= ordered_at
    return {
        "present": True, "found": True, "mandate_id": m["mandate_id"], "issued_at": m["issued_at"],
        "expires_at": m["expires_at"], "allowed_categories": allowed, "max_spend_inr": m["max_spend_inr"],
        "budget_inr": m.get("budget_inr"), "signature_valid": sig_ok, "cart_total_inr": total,
        "within_per_cart_limit": total <= m["max_spend_inr"], "within_allowed_categories": within_cats,
        "active_at_order_time": in_window and not revoked_before, "revoked_at": m.get("revoked_at"),
    }


def _factor(code: str, title: str, passed: bool, critical: bool, detail: str) -> Dict[str, Any]:
    return {"code": code, "title": title, "passed": bool(passed), "critical": critical, "detail": detail}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def build_evidence_pack(order_or_payment_id: str) -> Dict[str, Any]:
    order = _find_order(order_or_payment_id)
    if not order:
        raise LookupError(f"No Ambit order found for '{order_or_payment_id}'")
    cart = json.loads(order.get("cart_json") or "[]")
    events = _fetch_events(order["session_id"], order["order_id"])
    chat = _chat(order["session_id"])
    chain = verify_audit_integrity()

    gating = next((e for e in reversed(events) if e["event_type"] == "GATING_CHECK" and e["details"].get("gating_state") == "APPROVED"), None) \
        or next((e for e in reversed(events) if e["event_type"] == "GATING_CHECK"), None)
    gdetails = gating["details"] if gating else {}
    trace = gdetails.get("decision_trace", [])
    proof = gdetails.get("agent_proof")
    is_agent = bool(order.get("agent_id"))

    identity = {"agent_id": order.get("agent_id") or None, "is_agent_initiated": is_agent}
    proof_check = {"valid": False, "reason": "Not an agent-initiated order"}
    if is_agent:
        identity.update(get_agent_identity(order["agent_id"]))
        proof_check = reverify_proof(proof)
        identity["signature_proof"] = proof
        identity["signature_reverified_now"] = proof_check
    mandate = _mandate_check(order, cart) if is_agent else {"present": False}

    drift_flagged = any("INTENT_DRIFT" in line for line in trace)
    liability = order.get("liability_determination")
    buyer_step_up = liability == "USER_STEP_UP_APPROVED"
    manual_override = (liability == "MANUAL_OVERRIDE" or bool(order.get("approval_id"))) and not buyer_step_up
    approval = get_pending_approval(order["approval_id"]) if order.get("approval_id") else {}

    factors = [
        _factor("AGENT_SIGNATURE", "Request cryptographically signed by the registered agent key",
                proof_check.get("valid", False) if is_agent else True, is_agent,
                "Ed25519 signature over method, path, body hash, key id, timestamp and nonce re-verified against the registry."
                if is_agent else "Not applicable: not agent-initiated."),
        _factor("MANDATE_IN_SCOPE", "Purchase was inside a valid signed mandate",
                (mandate.get("signature_valid") and mandate.get("within_per_cart_limit") and mandate.get("within_allowed_categories")
                 and mandate.get("active_at_order_time")) if is_agent else True, is_agent,
                "Mandate signature, per-cart limit, allowed categories and validity window checked at order time."
                if is_agent else "Not applicable."),
        _factor("INTENT_MATCH", "Cart matched the buyer's stated intent", not drift_flagged, False,
                "No INTENT_DRIFT risk reason in the deterministic decision trace." if not drift_flagged
                else "Intent drift was flagged on this cart."),
        _factor("POLICY_APPROVED", "Approved by deterministic policy (no human override)", not manual_override, False,
                "Auto-approved within merchant limits." if not manual_override
                else "A human approver released this cart; still defensible but weaker than policy-approved."),
        *([_factor("BUYER_CONSENT", "The buyer personally approved this purchase (one-time-code step-up)", True, False,
                   f"Principal {approval.get('decided_by')} confirmed with a one-time code at {approval.get('decided_at')} "
                   f"(approval {order['approval_id']}). This is the agentic equivalent of 3-D Secure.")] if buyer_step_up else []),
        _factor("PAYMENT_CAPTURED", "Payment captured against a Razorpay order created by Ambit", order["status"] == "PAID", True,
                f"Order {order['order_id']} status={order['status']}, payment_id={order.get('payment_id')}."),
        _factor("AUDIT_CHAIN_INTACT", "Audit trail hash-chain verifies end to end", chain["intact"] and all(e["entry_hash_recomputes"] for e in events), True,
                "Every relevant entry's hash recomputes and the whole chain verifies." if chain["intact"]
                else f"Chain broken at log id {chain['broken_at_id']}."),
    ]
    critical_failed = [f for f in factors if f["critical"] and not f["passed"]]
    if buyer_step_up:
        # Explicit buyer consent outweighs gaps in the agent-side proof (as 3DS authentication does for cards).
        critical_failed = [f for f in critical_failed if f["code"] in ("PAYMENT_CAPTURED", "AUDIT_CHAIN_INTACT")]
    soft_failed = [f for f in factors if not f["critical"] and not f["passed"]]
    if critical_failed:
        strength, recommendation = "WEAK", "ACCEPT_AND_REFUND"
        why = "Critical evidence is missing: " + "; ".join(f["title"] for f in critical_failed) + ". Contesting is unlikely to succeed."
    elif soft_failed:
        strength, recommendation = "MODERATE", "CONTEST_WITH_CAUTION"
        why = "All critical evidence is present, with gaps: " + "; ".join(f["title"] for f in soft_failed) + "."
    else:
        strength, recommendation = "STRONG", "CONTEST"
        why = ("The buyer personally approved this purchase with a one-time code; capture and record integrity are demonstrable."
               if buyer_step_up else "Authorisation, scope, intent, capture and record integrity are all demonstrable.")

    respond_by = order.get("dispute_respond_by")
    respond_by_iso = datetime.fromtimestamp(respond_by, tz=timezone.utc).isoformat() if respond_by else None

    body: Dict[str, Any] = {
        "version": PACK_VERSION,
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "order": {k: order[k] for k in ("order_id", "merchant_id", "session_id", "amount_inr", "status", "payment_id", "payment_method",
                                         "refunded_inr", "refund_status", "created_at", "paid_at", "simulated", "liability_determination")},
        "dispute": {"dispute_id": order.get("dispute_id"), "status": order.get("dispute_status"), "amount_inr": order.get("dispute_amount_inr"),
                    "reason_code": order.get("dispute_reason_code"), "respond_by_utc": respond_by_iso},
        "cart": cart,
        "agent_identity": identity,
        "mandate": mandate,
        "buyer_communication": chat,
        "intent": gdetails.get("intent"),
        "decision_trace": trace,
        "timeline": [{k: e[k] for k in ("log_id", "timestamp", "event_type", "status", "reason", "liability_determination", "prev_hash", "entry_hash")}
                     for e in events],
        "audit_chain": {"globally_intact": chain["intact"], "broken_at_id": chain["broken_at_id"], "entries_included": len(events)},
        "assessment": {"evidence_strength": strength, "recommendation": recommendation, "rationale": why, "factors": factors,
                       "disclaimer": "Scores evidence completeness only. The outcome is decided by the issuing bank / card network / Razorpay."},
    }
    body["buyer_consent"] = ({"type": "OTP_STEP_UP", "principal_id": approval.get("decided_by"), "decided_at": approval.get("decided_at"),
                              "approval_id": order["approval_id"]} if buyer_step_up else None)
    body["verifiable_intent_receipt"] = _receipt_block(order)
    body["razorpay_evidence_mapping"] = _razorpay_mapping(body)
    return {"body": body, "seal": seal_pack(body)}


def _receipt_block(order: Dict[str, Any]) -> Dict[str, Any]:
    """The portable, offline-verifiable receipt (JWS) for this order, re-verified now."""
    try:
        from attestation import receipts
        jws = receipts.issue_for_order(order["order_id"])
        v = receipts.verify_receipt(jws, expected_order_id=order["order_id"], expected_amount_inr=order["amount_inr"])
        return {"jws": jws, "signature_valid": v["valid"], "kid": v.get("kid"), "jwks_url": "/.well-known/jwks.json"}
    except Exception as e:
        return {"jws": None, "signature_valid": False, "error": str(e)}


def _razorpay_mapping(body: Dict[str, Any]) -> Dict[str, Any]:
    """Which Ambit artefact belongs in which Razorpay dispute-evidence slot."""
    o, a = body["order"], body["assessment"]
    summary = (f"Order {o['order_id']} (₹{o['amount_inr']}) was "
               f"{'placed by a registered AI purchasing agent acting under a signed spending mandate' if body['agent_identity']['is_agent_initiated'] else 'placed by the customer'}. "
               f"Evidence strength: {a['evidence_strength']}. All records are hash-chained and sealed.")
    return {
        "summary": summary[:1000],
        "explanation_letter": "render_explanation_letter(pack) -> upload as PDF/text document",
        "customer_communication": f"{len(body['buyer_communication'])} chat messages (original buyer instruction + agent replies)",
        "access_activity_log": f"{len(body['timeline'])} hash-chained audit events (decision trace, payment and webhook timeline)",
        "others": [
            {"type": "agent_authorization_proof", "content": "Ed25519 signature proof + registered key + signed mandate"},
            {"type": "tamper_evident_audit_extract", "content": "prev_hash/entry_hash for every included event"},
            {"type": "verifiable_intent_receipt", "content": "Ed25519-signed JWS binding instruction, agent, mandate, cart and decision; verify with /.well-known/jwks.json"},
        ],
        "note": "Razorpay evidence slots reference uploaded document ids; upload the rendered documents via the Documents API, then submit.",
    }


def render_explanation_letter(pack: Dict[str, Any]) -> str:
    b = pack["body"]
    o, d, a, ident, m = b["order"], b["dispute"], b["assessment"], b["agent_identity"], b["mandate"]
    lines = [
        f"# Dispute Response - Order {o['order_id']}",
        "",
        f"**Payment:** {o.get('payment_id') or 'n/a'}  |  **Amount:** ₹{o['amount_inr']}  |  **Dispute:** {d.get('dispute_id') or 'n/a'} ({d.get('reason_code') or 'reason n/a'})",
        f"**Respond by (UTC):** {d.get('respond_by_utc') or 'n/a'}",
        "",
        f"## Assessment: {a['evidence_strength']} evidence -> {a['recommendation']}",
        a["rationale"],
        "",
        "## What was purchased",
    ]
    for it in b["cart"]:
        lines.append(f"- {it.get('quantity', 1)} x {it.get('name', it.get('sku'))} ({it.get('sku')}) - ₹{it.get('line_total', it.get('price_inr'))}")
    lines += ["", "## Who placed the order"]
    if ident["is_agent_initiated"]:
        sp = ident.get("signature_reverified_now", {})
        lines += [f"- Software agent `{ident['agent_id']}` (key `{(ident.get('signature_proof') or {}).get('key_id', 'n/a')}`).",
                  f"- Request signature re-verified against the registered public key: **{'VALID' if sp.get('valid') else 'NOT VALID'}**."]
        if m.get("found"):
            lines += [f"- Acting under mandate `{m['mandate_id']}` issued {m['issued_at']} (valid until {m['expires_at']}), "
                      f"allowed categories {m['allowed_categories']}, per-cart limit ₹{m['max_spend_inr']}"
                      + (f", total budget ₹{m['budget_inr']}" if m.get("budget_inr") else "") + ".",
                      f"- Mandate signature valid: **{m['signature_valid']}**; cart within limit: **{m['within_per_cart_limit']}**; "
                      f"categories allowed: **{m['within_allowed_categories']}**; active at order time: **{m['active_at_order_time']}**."]
    else:
        lines.append("- Placed directly by the customer through the merchant's authenticated checkout.")
    if b.get("buyer_consent"):
        bc = b["buyer_consent"]
        lines += [f"- **Buyer step-up consent:** principal `{bc['principal_id']}` approved this exact cart with a one-time code at {bc['decided_at']}."]
    rc = b.get("verifiable_intent_receipt") or {}
    if rc.get("jws"):
        lines += [f"- Verifiable intent receipt (JWS, key `{rc.get('kid')}`): signature **{'VALID' if rc.get('signature_valid') else 'NOT VALID'}**."]
    lines += ["", "## Buyer's original instruction"]
    lines += [f"> **{c['role']}** ({c['timestamp']}): {c['content']}" for c in b["buyer_communication"]] or ["> (no chat transcript retained for this session)"]
    lines += ["", "## Decision record (deterministic - no AI involved in the approval)"] + [f"- {t}" for t in b["decision_trace"]]
    lines += ["", "## Checklist"] + [f"- [{'x' if f['passed'] else ' '}] {f['title']}" + ("" if f["passed"] else f" - {f['detail']}") for f in a["factors"]]
    lines += ["", f"_Audit chain intact: {b['audit_chain']['globally_intact']} ({b['audit_chain']['entries_included']} entries included). "
                  "Pack seal verifiable via the Ambit evidence-verification endpoint._"]
    return "\n".join(lines)
