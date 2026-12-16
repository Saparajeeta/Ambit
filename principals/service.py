# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Principals: the *humans* on whose behalf agents spend.

Until now the only people in the system were merchant admins.  But the party who loses money when an agent
misbehaves, and who will raise the dispute, is the buyer.  This module gives the buyer first-class controls
that mirror what consumer fintechs (Slice, cards apps) ship for their own users:

* a personal API token (their "app session"),
* a **freeze** switch that stops every one of their agents at once,
* **step-up approval**: when a mandate policy says "ask me above Rs X", the cart waits for the buyer's own
  decision, confirmed with a one-time code (3DS-style: 6 digits, 10 min, 3 attempts),
* a feed of what their agents did.

A buyer's explicit step-up approval is the strongest piece of dispute evidence there is (it is what 3-D
Secure gives card issuers).  Orders released this way carry liability `USER_STEP_UP_APPROVED`, and the
merchant admin is *not allowed* to approve them on the buyer's behalf.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from audit.logger import (create_pending_approval, get_connection, get_pending_approval, log_event,
                          update_pending_approval)
from identity import mandates
from notifications import service as notify
from trust.ledger import update_trust_ledger

OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 3


class PrincipalError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _otp_hash(approval_id: str, otp: str) -> str:
    key = os.environ.get("MANDATE_SECRET_KEY", "").encode()
    return hmac.new(key, f"step-up|{approval_id}|{otp}".encode(), hashlib.sha256).hexdigest()


# --------------------------------------------------------------------------- lifecycle
def create_principal(display_name: str, contact: str = "") -> Dict[str, Any]:
    pid = f"prin_{uuid.uuid4().hex[:12]}"
    token = "pt_" + secrets.token_urlsafe(24)
    conn = get_connection()
    conn.execute("INSERT INTO principals (principal_id, display_name, contact, token_hash, created_at) VALUES (?,?,?,?,?)",
                 (pid, display_name, contact or None, _hash_token(token), datetime.utcnow().isoformat()))
    conn.commit()
    conn.close()
    return {"principal_id": pid, "display_name": display_name, "token": token}    # token is shown once


def get_principal(principal_id: str) -> Dict[str, Any]:
    conn = get_connection()
    r = conn.execute("SELECT principal_id, display_name, contact, frozen, frozen_reason, created_at FROM principals "
                     "WHERE principal_id = ?", (principal_id,)).fetchone()
    conn.close()
    return dict(r) if r else {}


def list_principals() -> List[Dict[str, Any]]:
    conn = get_connection()
    rows = conn.execute("SELECT principal_id, display_name, frozen, frozen_reason, created_at FROM principals ORDER BY created_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def authenticate(principal_id: str, token: Optional[str]) -> None:
    """Raises PrincipalError(401) unless the token belongs to this principal (constant-time)."""
    conn = get_connection()
    r = conn.execute("SELECT token_hash FROM principals WHERE principal_id = ?", (principal_id,)).fetchone()
    conn.close()
    expected = r["token_hash"] if r else _hash_token("no-such-principal")
    ok = hmac.compare_digest(expected, _hash_token(token or ""))
    if not (r and ok):
        raise PrincipalError(401, "Invalid principal id or token.")


def set_frozen(principal_id: str, frozen: bool, reason: str = "") -> Dict[str, Any]:
    conn = get_connection()
    conn.execute("UPDATE principals SET frozen = ?, frozen_reason = ? WHERE principal_id = ?",
                 (1 if frozen else 0, reason if frozen else None, principal_id))
    conn.commit()
    conn.close()
    log_event("SYSTEM", "SYSTEM", "principal", "PRINCIPAL_FREEZE", {"principal_id": principal_id, "frozen": frozen},
              f"Buyer {'froze' if frozen else 'unfroze'} all agent spending. {reason}", "SUCCESS")
    notify.notify_principal(principal_id, "PRINCIPAL_FROZEN" if frozen else "PRINCIPAL_UNFROZEN",
                            "All agent spending is " + ("FROZEN" if frozen else "enabled again"), {"reason": reason})
    return get_principal(principal_id)


def list_mandates_for(principal_id: str) -> List[Dict[str, Any]]:
    conn = get_connection()
    ids = [r["mandate_id"] for r in conn.execute("SELECT mandate_id FROM agent_mandates WHERE principal_id = ?", (principal_id,)).fetchall()]
    conn.close()
    out = []
    for m in mandates.list_mandates():
        if m["mandate_id"] in ids:
            m["today"] = mandates.usage_today(m["mandate_id"])
            m["policy"] = mandates.get_policy(m)
            out.append({k: v for k, v in m.items() if k not in ("signature", "policy_json")})
    return out


def revoke_own_mandate(principal_id: str, mandate_id: str, reason: str = "") -> bool:
    if mandates.mandate_principal(mandate_id) != principal_id:
        raise PrincipalError(404, "Mandate not found for this principal.")
    changed = mandates.revoke_mandate(mandate_id, reason or "revoked by buyer")
    if changed:
        row = mandates.get_mandate(mandate_id)
        log_event("SYSTEM", row.get("merchant_id", "SYSTEM"), "principal", "MANDATE_REVOKED",
                  {"mandate_id": mandate_id, "principal_id": principal_id}, f"Buyer revoked mandate: {reason}", "SUCCESS")
        notify.notify_merchant(row.get("merchant_id"), "MANDATE_REVOKED", "Buyer revoked a mandate",
                               {"mandate_id": mandate_id, "agent_id": row.get("agent_id")})
    return changed


# --------------------------------------------------------------------------- step-up
def open_step_up(*, approval_id: str, session_id: str, merchant_id: str, agent_id: str, cart_items: List[Dict[str, Any]],
                 total_inr: int, mandate_id: str, principal_id: str, agent_proof: Optional[Dict[str, Any]]) -> None:
    """Parks an agent cart until the buyer decides, and sends them a one-time code."""
    create_pending_approval(approval_id, session_id, merchant_id, agent_id or "", cart_items, total_inr)
    otp = f"{secrets.randbelow(10**6):06d}"
    expires = (datetime.utcnow() + timedelta(minutes=OTP_TTL_MINUTES)).isoformat()
    conn = get_connection()
    conn.execute("UPDATE pending_approvals SET mandate_id=?, agent_proof=?, approver_type='PRINCIPAL', principal_id=?, "
                 "otp_hash=?, otp_expires_at=? WHERE approval_id=?",
                 (mandate_id or None, json.dumps(agent_proof) if agent_proof else None, principal_id, _otp_hash(approval_id, otp),
                  expires, approval_id))
    conn.commit()
    conn.close()
    items = ", ".join(f"{i.get('quantity', 1)} x {i.get('name', i.get('sku', i.get('id')))}" for i in cart_items)
    notify.notify_principal(principal_id, "STEP_UP_REQUIRED", f"Approve ₹{total_inr} purchase by {agent_id}?",
                            {"approval_id": approval_id, "amount_inr": total_inr, "merchant_id": merchant_id, "agent_id": agent_id,
                             "items": items, "expires_at": expires}, secret=otp)


def list_step_ups(principal_id: str, status: str = "PENDING") -> List[Dict[str, Any]]:
    conn = get_connection()
    rows = conn.execute("SELECT approval_id, session_id, merchant_id, agent_id, cart_details, amount, created_at, status, "
                        "otp_expires_at, otp_attempts, decided_at FROM pending_approvals WHERE principal_id = ? AND approver_type='PRINCIPAL' "
                        "AND status = ? ORDER BY created_at DESC", (principal_id, status)).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["cart_details"] = json.loads(d["cart_details"])
        out.append(d)
    return out


def decide_step_up(principal_id: str, approval_id: str, approve: bool, otp: str = "") -> Dict[str, Any]:
    from checkout import service as checkout_service      # local import: avoids a cycle
    appr = get_pending_approval(approval_id)
    if not appr or appr.get("approver_type") != "PRINCIPAL" or appr.get("principal_id") != principal_id:
        raise PrincipalError(404, "Unknown approval for this principal.")
    if appr["status"] != "PENDING":
        raise PrincipalError(409, f"Approval already {appr['status']}.")
    merchant_id, agent_id = appr["merchant_id"], appr.get("agent_id") or ""

    if appr["otp_expires_at"] and appr["otp_expires_at"] < datetime.utcnow().isoformat():
        update_pending_approval(approval_id, "EXPIRED")
        raise PrincipalError(410, "This approval request has expired. Ask the agent to try again.")

    if not approve:
        update_pending_approval(approval_id, "REJECTED")
        _stamp(approval_id, principal_id)
        if agent_id:
            update_trust_ledger(agent_id, merchant_id, "BLOCKED")
        log_event(appr["session_id"], merchant_id, "principal", "APPROVAL_WORKFLOW", {"approval_id": approval_id, "principal_id": principal_id},
                  "Buyer declined the agent's cart.", "SUCCESS")
        payload = {"approval_id": approval_id, "decision": "REJECTED", "agent_id": agent_id, "amount_inr": appr["amount"]}
        notify.notify_merchant(merchant_id, "STEP_UP_DECIDED", "Buyer declined an agent purchase", payload)
        notify.notify_principal(principal_id, "STEP_UP_DECIDED", "You declined the purchase", payload)
        return {"status": "rejected", "approval_id": approval_id}

    # --- approve: the one-time code proves the *buyer* (not the agent, not the merchant) is deciding
    if appr["otp_attempts"] >= OTP_MAX_ATTEMPTS:
        update_pending_approval(approval_id, "REJECTED")
        raise PrincipalError(423, "Too many wrong codes; this request is locked. Ask the agent to try again.")
    if not (otp and hmac.compare_digest(_otp_hash(approval_id, otp.strip()), appr["otp_hash"] or "")):
        conn = get_connection()
        conn.execute("UPDATE pending_approvals SET otp_attempts = otp_attempts + 1 WHERE approval_id = ?", (approval_id,))
        conn.commit()
        conn.close()
        left = OTP_MAX_ATTEMPTS - appr["otp_attempts"] - 1
        log_event(appr["session_id"], merchant_id, "principal", "SECURITY_EVENT", {"approval_id": approval_id, "principal_id": principal_id},
                  "Wrong step-up code", "FAILED")
        raise PrincipalError(403, f"Incorrect code. {max(left, 0)} attempt(s) left.")

    cart_items = json.loads(appr["cart_details"])
    mandate_id = appr.get("mandate_id") or ""
    ok, reason, mid = mandates.resolve_mandate(agent_id, merchant_id, mandate_id, [{**i} for i in cart_items])
    if not ok and any(k in reason for k in ("revoked", "expired", "budget", "signature", "frozen", "policy")):
        update_pending_approval(approval_id, "REJECTED")
        log_event(appr["session_id"], merchant_id, "principal", "MANDATE_VIOLATION", {"approval_id": approval_id, "mandate_id": mid},
                  f"Step-up approval refused: {reason}", "BLOCKED")
        raise PrincipalError(409, f"Cannot approve: {reason}")

    update_pending_approval(approval_id, "APPROVED")
    paid = checkout_service.execute_payment(
        cart_items=cart_items, merchant_id=merchant_id, session_id=appr["session_id"], agent_id=agent_id,
        actor_type="ai_buyer", mandate_id=mid or mandate_id, liability="USER_STEP_UP_APPROVED", approval_id=approval_id,
        log_actor="principal")
    if not paid.payment_successful:
        update_pending_approval(approval_id, "PENDING")
        raise PrincipalError(502, f"Approval recorded but the payment order failed: {paid.payment_error}")
    _stamp(approval_id, principal_id)
    if agent_id:
        update_trust_ledger(agent_id, merchant_id, "CLEAN")
    log_event(appr["session_id"], merchant_id, "principal", "APPROVAL_WORKFLOW",
              {"approval_id": approval_id, "order_id": paid.order_id, "principal_id": principal_id, "method": "OTP_STEP_UP"},
              "Buyer approved the agent's cart with a one-time code.", "SUCCESS", liability_determination="USER_STEP_UP_APPROVED")
    payload = {"approval_id": approval_id, "decision": "APPROVED", "order_id": paid.order_id, "agent_id": agent_id, "amount_inr": appr["amount"]}
    notify.notify_merchant(merchant_id, "STEP_UP_DECIDED", "Buyer approved an agent purchase", payload)
    notify.notify_principal(principal_id, "STEP_UP_DECIDED", "You approved the purchase", payload)
    return {"status": "approved", "approval_id": approval_id, "order_id": paid.order_id, "payment_link_url": paid.payment_link_url}


def _stamp(approval_id: str, principal_id: str) -> None:
    conn = get_connection()
    conn.execute("UPDATE pending_approvals SET decided_at = ?, decided_by = ? WHERE approval_id = ?",
                 (datetime.utcnow().isoformat(), principal_id, approval_id))
    conn.commit()
    conn.close()
