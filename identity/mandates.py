# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Signed spending mandates with a *budget ledger*.

Razorpay's UPI Reserve Pay lets a user block an amount for a merchant once and
then allows several debits inside that block, with instant revocation.  That is
a *bank-enforced* mandate.  This module is the merchant-side mirror of the same
life-cycle so Ambit can refuse an agent *before* a debit is even attempted:

    reserve  -> when a cart is approved and an order is created   (hold)
    settle   -> when Razorpay confirms the payment is captured     (spent)
    release  -> when the order expires / the payment never happens (hold freed)
    revoke   -> instantly, by the operator ("kill switch")

remaining = budget_inr - spent_inr - reserved_inr
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from audit.logger import get_connection

SIG_V1 = 1   # legacy: unseparated concatenation, no budget
SIG_V2 = 2   # separated + budget bound into the signature
SIG_V3 = 3   # + principal (the human who delegated) and spending policy bound into the signature

IST = timedelta(hours=5, minutes=30)
POLICY_KEYS = {"daily_cap_inr", "max_txn_per_day", "allowed_hours_ist", "step_up_above_inr"}


def _utcnow() -> datetime:
    return datetime.utcnow()


def validate_policy(policy: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Buyer-owned spending controls (the 'Slice' layer): things a *person* wants to say about
    their agent that a merchant never would.

      daily_cap_inr       total this mandate may commit per IST calendar day
      max_txn_per_day     number of orders per IST day
      allowed_hours_ist   [start, end) hour window in IST, may wrap midnight, e.g. [8, 22]
      step_up_above_inr   carts above this need the buyer's own OTP approval (like 3DS)
    """
    if not policy:
        return {}
    unknown = set(policy) - POLICY_KEYS
    if unknown:
        raise ValueError(f"unknown policy keys: {sorted(unknown)}")
    out: Dict[str, Any] = {}
    for key in ("daily_cap_inr", "max_txn_per_day", "step_up_above_inr"):
        if key in policy and policy[key] is not None:
            v = policy[key]
            if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
                raise ValueError(f"{key} must be a positive integer")
            out[key] = v
    if policy.get("allowed_hours_ist") is not None:
        w = policy["allowed_hours_ist"]
        if (not isinstance(w, (list, tuple)) or len(w) != 2 or not all(isinstance(h, int) and not isinstance(h, bool) for h in w)
                or not all(0 <= h <= 24 for h in w) or w[0] == w[1]):
            raise ValueError("allowed_hours_ist must be [start_hour, end_hour] with 0 <= hour <= 24 and start != end")
        out["allowed_hours_ist"] = [w[0], w[1]]
    return out


def canonical_policy(policy: Optional[Dict[str, Any]]) -> str:
    return json.dumps(policy or {}, sort_keys=True, separators=(",", ":"))


def _secret() -> bytes:
    secret = os.environ.get("MANDATE_SECRET_KEY", "")
    if not secret:
        # Never fall back to a default: a known key would let anyone forge mandates.
        raise RuntimeError("MANDATE_SECRET_KEY is not configured")
    return secret.encode()


def _payload(row_like: Dict[str, Any], version: int) -> bytes:
    if version == SIG_V1:
        return (f"{row_like['agent_id']}{row_like['merchant_id']}{row_like['allowed_categories']}"
                f"{row_like['max_spend_inr']}{row_like['expires_at']}").encode()
    budget = row_like.get("budget_inr")
    if version == SIG_V3:
        return "|".join([
            "mandate-v3", row_like["agent_id"], row_like["merchant_id"], row_like["allowed_categories"],
            str(row_like["max_spend_inr"]), "none" if budget is None else str(budget), row_like["expires_at"],
            row_like.get("principal_id") or "none", row_like.get("policy_json") or "{}",
        ]).encode()
    return "|".join([
        "mandate-v2", row_like["agent_id"], row_like["merchant_id"], row_like["allowed_categories"],
        str(row_like["max_spend_inr"]), "none" if budget is None else str(budget), row_like["expires_at"],
    ]).encode()


def sign_mandate(row_like: Dict[str, Any], version: int = SIG_V2) -> str:
    return hmac.new(_secret(), _payload(row_like, version), hashlib.sha256).hexdigest()


def issue_mandate(agent_id: str, merchant_id: str, allowed_categories: List[str], max_spend_inr: int,
                  expires_in_hours: int = 24, budget_inr: Optional[int] = None,
                  principal_id: Optional[str] = None, policy: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if max_spend_inr <= 0:
        raise ValueError("max_spend_inr must be positive")
    if budget_inr is not None and budget_inr < max_spend_inr:
        raise ValueError("budget_inr must be >= max_spend_inr (per-cart limit)")
    policy = validate_policy(policy)
    if policy.get("step_up_above_inr") and not principal_id:
        raise ValueError("step_up_above_inr requires a principal_id (someone has to approve)")
    if policy.get("daily_cap_inr") and policy["daily_cap_inr"] < 1:
        raise ValueError("daily_cap_inr must be positive")
    mandate_id = f"mand_{uuid.uuid4().hex[:12]}"
    issued = datetime.utcnow()
    expires = issued + timedelta(hours=expires_in_hours)
    cats = json.dumps(sorted(allowed_categories))
    row = {
        "agent_id": agent_id, "merchant_id": merchant_id, "allowed_categories": cats,
        "max_spend_inr": max_spend_inr, "budget_inr": budget_inr, "expires_at": expires.isoformat(),
        "principal_id": principal_id, "policy_json": canonical_policy(policy),
    }
    signature = sign_mandate(row, SIG_V3)
    conn = get_connection()
    conn.execute(
        """INSERT INTO agent_mandates (mandate_id, agent_id, merchant_id, allowed_categories, max_spend_inr,
           issued_at, expires_at, signature, budget_inr, reserved_inr, spent_inr, sig_version,
           principal_id, policy_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?)""",
        (mandate_id, agent_id, merchant_id, cats, max_spend_inr, issued.isoformat(), expires.isoformat(),
         signature, budget_inr, SIG_V3, principal_id, row["policy_json"]),
    )
    conn.commit()
    conn.close()
    return {"mandate_id": mandate_id, "signature": signature, "expires_at": expires.isoformat(),
            "budget_inr": budget_inr, "principal_id": principal_id, "policy": policy}


def _fetch(agent_id: str, merchant_id: str, mandate_id: str = ""):
    conn = get_connection()
    cur = conn.cursor()
    if mandate_id:
        cur.execute("SELECT * FROM agent_mandates WHERE mandate_id = ? AND agent_id = ? AND merchant_id = ?",
                    (mandate_id, agent_id, merchant_id))
    else:
        cur.execute("SELECT * FROM agent_mandates WHERE agent_id = ? AND merchant_id = ? AND expires_at > ? "
                    "AND revoked_at IS NULL ORDER BY issued_at DESC LIMIT 1",
                    (agent_id, merchant_id, datetime.utcnow().isoformat()))
    row = cur.fetchone()
    conn.close()
    return row


def remaining_budget(row) -> Optional[int]:
    if row["budget_inr"] is None:
        return None
    return int(row["budget_inr"]) - int(row["spent_inr"] or 0) - int(row["reserved_inr"] or 0)


def resolve_mandate(agent_id: str, merchant_id: str, mandate_id: str,
                    cart_items: List[Dict[str, Any]]) -> Tuple[bool, str, str]:
    """
    Validates a mandate against a cart. Returns (ok, reason, mandate_id_used).
    Read-only: the atomic budget hold happens in reserve_budget().
    """
    if not agent_id:
        return True, "", ""  # humans don't need mandates

    row = _fetch(agent_id, merchant_id, mandate_id)
    if not row:
        return False, "No valid mandate found for this agent.", ""
    mid = row["mandate_id"]

    if row["revoked_at"]:
        return False, f"Mandate was revoked ({row['revoked_reason'] or 'no reason given'}).", mid
    if row["expires_at"] < datetime.utcnow().isoformat():
        return False, "Mandate has expired.", mid

    version = row["sig_version"] if "sig_version" in row.keys() and row["sig_version"] else SIG_V1
    expected = sign_mandate(dict(row), version)
    if not hmac.compare_digest(expected, row["signature"]):
        return False, "Mandate signature verification failed.", mid

    allowed = json.loads(row["allowed_categories"])
    total_inr = sum(item.get("price_inr", 0) for item in cart_items)
    if total_inr > row["max_spend_inr"]:
        return False, f"Cart total ({total_inr}) exceeds mandate max spend ({row['max_spend_inr']}).", mid
    for item in cart_items:
        if item.get("category") not in allowed:
            return False, f"Cart contains unallowed category: {item.get('category')}.", mid

    rem = remaining_budget(row)
    if rem is not None and total_inr > rem:
        return False, (f"Cart total ({total_inr}) exceeds remaining mandate budget "
                       f"(₹{max(rem, 0)} of ₹{row['budget_inr']} left)."), mid

    # Buyer-owned controls: freeze switch and spending policy
    pid = row["principal_id"] if "principal_id" in row.keys() else None
    if pid and _principal_frozen(pid):
        return False, "Buyer has frozen all agent spending (principal frozen).", mid
    ok, why = check_policy(row, total_inr)
    if not ok:
        return False, why, mid
    return True, "", mid


def _principal_frozen(principal_id: str) -> bool:
    conn = get_connection()
    r = conn.execute("SELECT frozen FROM principals WHERE principal_id = ?", (principal_id,)).fetchone()
    conn.close()
    return bool(r and r["frozen"])


def get_policy(row_or_id) -> Dict[str, Any]:
    row = row_or_id
    if isinstance(row_or_id, str):
        conn = get_connection()
        row = conn.execute("SELECT policy_json FROM agent_mandates WHERE mandate_id = ?", (row_or_id,)).fetchone()
        conn.close()
    try:
        return json.loads((row["policy_json"] if row else None) or "{}")
    except (TypeError, KeyError, json.JSONDecodeError):
        return {}


def ist_day_bounds_utc(now_utc: datetime) -> Tuple[str, str]:
    ist_now = now_utc + IST
    start_ist = ist_now.replace(hour=0, minute=0, second=0, microsecond=0)
    return (start_ist - IST).isoformat(), (start_ist + timedelta(days=1) - IST).isoformat()


def usage_today(mandate_id: str, now_utc: Optional[datetime] = None) -> Dict[str, int]:
    """Committed spend/count for this mandate in the current IST day (failed/expired orders don't count)."""
    now_utc = now_utc or _utcnow()
    lo, hi = ist_day_bounds_utc(now_utc)
    conn = get_connection()
    r = conn.execute(
        "SELECT COALESCE(SUM(amount_inr),0) AS spent, COUNT(*) AS n FROM orders WHERE mandate_id = ? "
        "AND status IN ('CREATED','ATTEMPTED','PAID') AND created_at >= ? AND created_at < ?", (mandate_id, lo, hi)).fetchone()
    conn.close()
    return {"spent_inr": int(r["spent"]), "orders": int(r["n"])}


def check_policy(row, total_inr: int, now_utc: Optional[datetime] = None) -> Tuple[bool, str]:
    policy = get_policy(row)
    if not policy:
        return True, ""
    now_utc = now_utc or _utcnow()
    window = policy.get("allowed_hours_ist")
    if window:
        hour = (now_utc + IST).hour
        start, end = window
        inside = (start <= hour < end) if start < end else (hour >= start or hour < end)
        if not inside:
            return False, f"Mandate policy: purchases are only allowed between {start:02d}:00 and {end:02d}:00 IST (now {hour:02d}:xx)."
    if policy.get("daily_cap_inr") or policy.get("max_txn_per_day"):
        used = usage_today(row["mandate_id"], now_utc)
        cap, n_cap = policy.get("daily_cap_inr"), policy.get("max_txn_per_day")
        if cap and used["spent_inr"] + total_inr > cap:
            return False, (f"Mandate policy: daily cap ₹{cap} would be exceeded "
                           f"(₹{used['spent_inr']} already committed today + ₹{total_inr}).")
        if n_cap and used["orders"] + 1 > n_cap:
            return False, f"Mandate policy: at most {n_cap} orders per day ({used['orders']} already placed today)."
    return True, ""


def step_up_threshold(mandate_id: str) -> Optional[int]:
    return get_policy(mandate_id).get("step_up_above_inr") if mandate_id else None


def mandate_principal(mandate_id: str) -> Optional[str]:
    if not mandate_id:
        return None
    conn = get_connection()
    r = conn.execute("SELECT principal_id FROM agent_mandates WHERE mandate_id = ?", (mandate_id,)).fetchone()
    conn.close()
    return r["principal_id"] if r else None


def verify_agent_mandate(agent_id: str, merchant_id: str, mandate_id: str,
                         cart_items: List[Dict[str, Any]]) -> Tuple[bool, str]:
    """Backwards-compatible (ok, reason) wrapper."""
    ok, reason, _ = resolve_mandate(agent_id, merchant_id, mandate_id, cart_items)
    return ok, reason


# ---------------------------------------------------------------------------
# Budget ledger (atomic)
# ---------------------------------------------------------------------------
def reserve_budget(mandate_id: str, amount_inr: int) -> Tuple[bool, str]:
    """Atomically places a hold. No-op (ok) for mandates without a cumulative budget."""
    if not mandate_id:
        return True, ""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        cur.execute("SELECT * FROM agent_mandates WHERE mandate_id = ?", (mandate_id,))
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return False, "Mandate not found."
        if row["revoked_at"]:
            conn.rollback()
            return False, "Mandate was revoked."
        if row["budget_inr"] is None:
            conn.rollback()
            return True, ""
        rem = remaining_budget(row)
        if amount_inr > rem:
            conn.rollback()
            return False, f"Insufficient mandate budget: need ₹{amount_inr}, ₹{max(rem, 0)} remaining."
        cur.execute("UPDATE agent_mandates SET reserved_inr = reserved_inr + ? WHERE mandate_id = ?",
                    (amount_inr, mandate_id))
        conn.commit()
        return True, ""
    finally:
        conn.close()


def settle_budget(mandate_id: str, amount_inr: int) -> None:
    """Hold -> spent (payment captured)."""
    if not mandate_id:
        return
    conn = get_connection()
    conn.execute("UPDATE agent_mandates SET reserved_inr = MAX(reserved_inr - ?, 0), spent_inr = spent_inr + ? "
                 "WHERE mandate_id = ? AND budget_inr IS NOT NULL", (amount_inr, amount_inr, mandate_id))
    conn.commit()
    conn.close()


def record_spend_without_hold(mandate_id: str, amount_inr: int) -> None:
    """Money moved although the hold had been released (late capture): count it as spent."""
    if not mandate_id:
        return
    conn = get_connection()
    conn.execute("UPDATE agent_mandates SET spent_inr = spent_inr + ? WHERE mandate_id = ? AND budget_inr IS NOT NULL",
                 (amount_inr, mandate_id))
    conn.commit()
    conn.close()


def release_budget(mandate_id: str, amount_inr: int) -> None:
    """Hold freed (order expired / abandoned)."""
    if not mandate_id:
        return
    conn = get_connection()
    conn.execute("UPDATE agent_mandates SET reserved_inr = MAX(reserved_inr - ?, 0) "
                 "WHERE mandate_id = ? AND budget_inr IS NOT NULL", (amount_inr, mandate_id))
    conn.commit()
    conn.close()


def revoke_mandate(mandate_id: str, reason: str = "") -> bool:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("UPDATE agent_mandates SET revoked_at = ?, revoked_reason = ? WHERE mandate_id = ? AND revoked_at IS NULL",
                (datetime.utcnow().isoformat(), reason, mandate_id))
    changed = cur.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def get_mandate(mandate_id: str) -> Dict[str, Any]:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM agent_mandates WHERE mandate_id = ?", (mandate_id,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return {}
    d = dict(row)
    d["remaining_budget_inr"] = remaining_budget(row)
    return d


def list_mandates(merchant_id: Optional[str] = None, agent_id: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection()
    cur = conn.cursor()
    q, params = "SELECT * FROM agent_mandates WHERE 1=1", []
    if merchant_id:
        q += " AND merchant_id = ?"; params.append(merchant_id)
    if agent_id:
        q += " AND agent_id = ?"; params.append(agent_id)
    cur.execute(q + " ORDER BY issued_at DESC", params)
    out = []
    for row in cur.fetchall():
        d = dict(row)
        d["remaining_budget_inr"] = remaining_budget(row)
        d["state"] = ("REVOKED" if row["revoked_at"] else
                      "EXPIRED" if row["expires_at"] < datetime.utcnow().isoformat() else "ACTIVE")
        out.append(d)
    conn.close()
    return out
