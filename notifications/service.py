# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Notifications and outbound merchant webhooks.

Two audiences:

* **Principals (buyers)** get an in-app feed: "your agent bought X", "approve this?", "your
  agent was suspended".  Step-up OTPs ride in a separate `secret` column that the feed never returns
  (a real deployment hands it to an SMS/push gateway; the simulator can expose it for demos).
* **Merchants** get signed webhooks (`X-Ambit-Signature: t=<unix>,v1=<hmac>`) so their own OMS /
  fraud tooling can react to agent activity without polling.  Delivery goes through a durable
  outbox with exponential backoff, because the receiving server being down must not lose events -
  the same contract Razorpay gives *us*.

Notifications are best-effort side effects: a failure here must never break a payment, so every
public `notify_*` helper swallows (and logs) its own errors.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from audit.logger import get_connection

MAX_ATTEMPTS = 6
SIGNATURE_TOLERANCE_S = 300


def _now_iso() -> str:
    return datetime.utcnow().isoformat()


def simulate_notifications() -> bool:
    return os.environ.get("AMBIT_SIMULATE_NOTIFICATIONS", "false").lower() == "true"


# --------------------------------------------------------------------------- recipients
def _insert(recipient_type: str, recipient_id: str, kind: str, title: str, payload: Dict[str, Any],
            secret: Optional[str] = None) -> str:
    nid = f"ntf_{uuid.uuid4().hex[:14]}"
    status = "N/A"
    next_attempt = None
    if recipient_type == "merchant":
        hook = get_webhook(recipient_id)
        status = "PENDING" if hook and hook["active"] else "NO_ENDPOINT"
        next_attempt = _now_iso() if status == "PENDING" else None
    conn = get_connection()
    conn.execute(
        "INSERT INTO notifications (id, recipient_type, recipient_id, kind, title, payload, secret, created_at, "
        "delivery_status, next_attempt_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (nid, recipient_type, recipient_id, kind, title, json.dumps(payload, default=str), secret, _now_iso(), status, next_attempt))
    conn.commit()
    conn.close()
    return nid


def notify_principal(principal_id: Optional[str], kind: str, title: str, payload: Dict[str, Any], secret: Optional[str] = None) -> str:
    if not principal_id:
        return ""
    try:
        return _insert("principal", principal_id, kind, title, payload, secret)
    except Exception as e:      # never break the payment path
        print(f"[notifications] principal notify failed: {e}")
        return ""


def notify_merchant(merchant_id: Optional[str], kind: str, title: str, payload: Dict[str, Any]) -> str:
    if not merchant_id:
        return ""
    try:
        return _insert("merchant", merchant_id, kind, title, payload)
    except Exception as e:
        print(f"[notifications] merchant notify failed: {e}")
        return ""


def notify_order_parties(order: Dict[str, Any], kind: str, title: str, extra: Optional[Dict[str, Any]] = None) -> None:
    """Merchant + (if the mandate has one) the buyer, with the same facts."""
    from identity import mandates
    payload = {"order_id": order.get("order_id"), "amount_inr": order.get("amount_inr"), "agent_id": order.get("agent_id") or None,
               "mandate_id": order.get("mandate_id"), "status": order.get("status"), **(extra or {})}
    notify_merchant(order.get("merchant_id"), kind, title, payload)
    notify_principal(mandates.mandate_principal(order.get("mandate_id") or ""), kind, title, payload)


def list_feed(recipient_type: str, recipient_id: str, limit: int = 50, unread_only: bool = False) -> List[Dict[str, Any]]:
    conn = get_connection()
    q = "SELECT * FROM notifications WHERE recipient_type = ? AND recipient_id = ?"
    if unread_only:
        q += " AND read_at IS NULL"
    rows = conn.execute(q + " ORDER BY created_at DESC, rowid DESC LIMIT ?", (recipient_type, recipient_id, limit)).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = {k: r[k] for k in ("id", "kind", "title", "created_at", "read_at", "delivery_status", "attempts", "last_error")}
        d["payload"] = json.loads(r["payload"])
        if r["secret"] and simulate_notifications():
            d["simulated_otp"] = r["secret"]       # stands in for the SMS the buyer would receive
        out.append(d)
    return out


def mark_read(recipient_type: str, recipient_id: str) -> int:
    conn = get_connection()
    cur = conn.execute("UPDATE notifications SET read_at = ? WHERE recipient_type = ? AND recipient_id = ? AND read_at IS NULL",
                       (_now_iso(), recipient_type, recipient_id))
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


# --------------------------------------------------------------------------- merchant webhooks
def validate_webhook_url(url: str) -> Tuple[bool, str]:
    """
    SSRF guard.  Merchants give us a URL we will POST to from inside our network, so refuse anything that
    resolves to loopback / private / link-local space, and require HTTPS.
    (AMBIT_ALLOW_INSECURE_WEBHOOKS=true relaxes both for local development.)
    """
    p = urlparse(url or "")
    relaxed = os.environ.get("AMBIT_ALLOW_INSECURE_WEBHOOKS", "false").lower() == "true"
    if p.scheme not in ("https", "http") or not p.hostname:
        return False, "Webhook URL must be an absolute http(s) URL."
    if p.scheme != "https" and not relaxed:
        return False, "Webhook URL must use HTTPS."
    if p.username or p.password:
        return False, "Credentials in the URL are not allowed."
    if relaxed:
        return True, ""
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False, "Webhook host does not resolve."
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False, f"Webhook host resolves to a non-public address ({ip})."
    return True, ""


def register_webhook(merchant_id: str, url: str) -> Dict[str, Any]:
    ok, why = validate_webhook_url(url)
    if not ok:
        raise ValueError(why)
    secret = "whsec_" + secrets.token_urlsafe(32)
    conn = get_connection()
    conn.execute("INSERT INTO merchant_webhooks (merchant_id, url, secret, active, created_at) VALUES (?,?,?,1,?) "
                 "ON CONFLICT(merchant_id) DO UPDATE SET url=excluded.url, secret=excluded.secret, active=1",
                 (merchant_id, url, secret, _now_iso()))
    conn.commit()
    conn.close()
    return {"merchant_id": merchant_id, "url": url, "signing_secret": secret}   # secret is shown once


def get_webhook(merchant_id: str) -> Dict[str, Any]:
    conn = get_connection()
    r = conn.execute("SELECT * FROM merchant_webhooks WHERE merchant_id = ?", (merchant_id,)).fetchone()
    conn.close()
    return dict(r) if r else {}


def sign(secret: str, timestamp: int, body: bytes) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, header: str, body: bytes, tolerance_s: int = SIGNATURE_TOLERANCE_S,
                     now: Optional[float] = None) -> bool:
    """Reference verifier for merchants (Stripe-style `t=...,v1=...`): constant-time, replay-window bounded."""
    try:
        parts = dict(kv.split("=", 1) for kv in header.split(","))
        ts, sig = int(parts["t"]), parts["v1"]
    except (KeyError, ValueError):
        return False
    if abs((now if now is not None else time.time()) - ts) > tolerance_s:
        return False
    return hmac.compare_digest(sign(secret, ts, body), sig)


def _default_sender(url: str, headers: Dict[str, str], body: bytes) -> int:
    import httpx
    return httpx.post(url, content=body, headers=headers, timeout=5.0, follow_redirects=False).status_code


def flush_outbox(sender: Optional[Callable[[str, Dict[str, str], bytes], int]] = None, limit: int = 50,
                 now: Optional[datetime] = None) -> Dict[str, int]:
    """Attempts every due delivery once. Backoff: 30s * 2^attempts (max 1h); FAILED after MAX_ATTEMPTS."""
    sender = sender or _default_sender
    now = now or datetime.utcnow()
    conn = get_connection()
    due = conn.execute("SELECT * FROM notifications WHERE recipient_type='merchant' AND delivery_status='PENDING' "
                       "AND next_attempt_at <= ? ORDER BY created_at LIMIT ?", (now.isoformat(), limit)).fetchall()
    conn.close()
    stats = {"attempted": 0, "delivered": 0, "retry_scheduled": 0, "failed": 0}
    for n in due:
        hook = get_webhook(n["recipient_id"])
        stats["attempted"] += 1
        err = ""
        if not hook or not hook["active"]:
            err = "no active webhook endpoint"
        else:
            body = json.dumps({"id": n["id"], "type": n["kind"], "created_at": n["created_at"],
                               "data": json.loads(n["payload"])}, sort_keys=True).encode()
            ts = int(now.replace(tzinfo=timezone.utc).timestamp())      # `now` is naive UTC; never use local-time .timestamp()
            headers = {"Content-Type": "application/json", "X-Ambit-Event-Id": n["id"], "X-Ambit-Event": n["kind"],
                       "X-Ambit-Signature": f"t={ts},v1={sign(hook['secret'], ts, body)}"}
            try:
                code = sender(hook["url"], headers, body)
                if 200 <= code < 300:
                    err = ""
                else:
                    err = f"HTTP {code}"
            except Exception as e:      # network errors are retryable
                err = f"{type(e).__name__}: {e}"[:200]
        attempts = n["attempts"] + 1
        conn = get_connection()
        if not err:
            conn.execute("UPDATE notifications SET delivery_status='DELIVERED', attempts=?, last_error=NULL, next_attempt_at=NULL WHERE id=?",
                         (attempts, n["id"]))
            stats["delivered"] += 1
        elif attempts >= MAX_ATTEMPTS:
            conn.execute("UPDATE notifications SET delivery_status='FAILED', attempts=?, last_error=?, next_attempt_at=NULL WHERE id=?",
                         (attempts, err, n["id"]))
            stats["failed"] += 1
        else:
            nxt = (now + timedelta(seconds=min(30 * 2 ** attempts, 3600))).isoformat()
            conn.execute("UPDATE notifications SET attempts=?, last_error=?, next_attempt_at=? WHERE id=?", (attempts, err, nxt, n["id"]))
            stats["retry_scheduled"] += 1
        conn.commit()
        conn.close()
    return stats
