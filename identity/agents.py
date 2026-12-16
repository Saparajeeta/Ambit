# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Cryptographic agent identity for Ambit.

Problem this solves
-------------------
Until now an agent was just a string (`agent_id`) in a JSON body.  Anybody could
send `agent_id="verified_agent_with_100_clean_txns"` and inherit its trust score,
its mandates and its spending authority - and a misbehaving agent could dodge a
bad reputation simply by renaming itself.  A trust ledger is only as good as the
identity it is keyed on.

Design (deliberately close to Visa's Trusted Agent Protocol, which builds on
HTTP Message Signatures / RFC 9421 with Ed25519):

* Every agent holds an Ed25519 key pair.  The merchant/operator registers the
  *public* key (``agent_keys`` table).  ``key_id`` is a SHA-256 thumbprint of the
  raw public key, so it cannot be chosen by the agent.
* Every request is signed over a canonical string binding the HTTP method, path,
  SHA-256 of the raw body (so ``agent_id``, ``query``, ``mandate_id`` ... are all
  covered), the key id, a timestamp and a single-use nonce.
* The server rejects: unknown / suspended / revoked keys, a key that belongs to a
  different ``agent_id`` than the one claimed, stale timestamps (clock-skew
  window) and replayed nonces.

NOTE: this is "RFC 9421-inspired", not a byte-exact RFC 9421 implementation.  The
canonical string is documented below so a compliant verifier is easy to swap in.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from audit.logger import get_connection

CANONICAL_VERSION = "AMBIT-AGENT-SIG-V1"
H_KEY_ID = "x-agent-key-id"
H_TIMESTAMP = "x-agent-timestamp"
H_NONCE = "x-agent-nonce"
H_SIGNATURE = "x-agent-signature"

# Actors that are software agents and therefore MUST prove their identity.
AGENT_ACTORS = ("ai_buyer", "mcp_agent")

VALID_STATUSES = ("ACTIVE", "SUSPENDED", "REVOKED")


def agent_auth_mode() -> str:
    """'enforce' (default, secure) or 'permissive' (legacy demos / unit tests)."""
    return "permissive" if os.environ.get("AMBIT_AGENT_AUTH", "enforce").lower() == "permissive" else "enforce"


def clock_skew_seconds() -> int:
    try:
        return int(os.environ.get("AMBIT_AGENT_CLOCK_SKEW_SECONDS", "300"))
    except ValueError:
        return 300


def canonical_string(method: str, path: str, body_sha256: str, key_id: str, timestamp: str, nonce: str) -> str:
    """The exact byte string an agent signs. One field per line, fixed order."""
    return "\n".join([CANONICAL_VERSION, method.upper(), path, body_sha256, key_id, str(timestamp), nonce])


def body_digest(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def key_id_for_public_key(public_key_raw: bytes) -> str:
    return "key_" + hashlib.sha256(public_key_raw).hexdigest()[:20]


@dataclass
class AuthResult:
    ok: bool
    reason: str = ""
    code: str = ""           # machine-readable failure code
    agent_id: str = ""
    key_id: str = ""
    proof: Dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------------------
# Registry
# ----------------------------------------------------------------------------
def _decode_public_key(public_key_b64: str) -> bytes:
    try:
        raw = base64.b64decode(public_key_b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("public_key_b64 is not valid base64")
    if len(raw) != 32:
        raise ValueError("Ed25519 public key must be exactly 32 raw bytes (base64 encoded)")
    Ed25519PublicKey.from_public_bytes(raw)  # raises ValueError if malformed
    return raw


def register_agent_key(agent_id: str, public_key_b64: str, label: str = "") -> Dict[str, Any]:
    """Registers (or re-activates) a public key for an agent. Idempotent per key."""
    if not agent_id or not agent_id.strip():
        raise ValueError("agent_id is required")
    raw = _decode_public_key(public_key_b64)
    key_id = key_id_for_public_key(raw)
    now = datetime.utcnow().isoformat()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT agent_id FROM agent_keys WHERE key_id = ?", (key_id,))
        row = cur.fetchone()
        if row and row["agent_id"] != agent_id:
            raise ValueError("This public key is already registered to a different agent")
        if row:
            cur.execute("UPDATE agent_keys SET status='ACTIVE', status_changed_at=?, label=COALESCE(NULLIF(?, ''), label) WHERE key_id=?",
                        (now, label, key_id))
        else:
            cur.execute(
                "INSERT INTO agent_keys (key_id, agent_id, public_key_b64, status, label, created_at) VALUES (?, ?, ?, 'ACTIVE', ?, ?)",
                (key_id, agent_id, public_key_b64, label, now),
            )
        conn.commit()
    finally:
        conn.close()
    return {"agent_id": agent_id, "key_id": key_id, "status": "ACTIVE"}


def set_key_status(key_id: str, status: str, reason: str = "") -> bool:
    if status not in VALID_STATUSES:
        raise ValueError(f"status must be one of {VALID_STATUSES}")
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("UPDATE agent_keys SET status=?, status_changed_at=?, status_reason=? WHERE key_id=?",
                (status, datetime.utcnow().isoformat(), reason, key_id))
    changed = cur.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def set_agent_status(agent_id: str, status: str, reason: str = "") -> int:
    """Kill switch: suspends / revokes every key of an agent at once."""
    if status not in VALID_STATUSES:
        raise ValueError(f"status must be one of {VALID_STATUSES}")
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("UPDATE agent_keys SET status=?, status_changed_at=?, status_reason=? WHERE agent_id=?",
                (status, datetime.utcnow().isoformat(), reason, agent_id))
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


def list_agent_keys(agent_id: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection()
    cur = conn.cursor()
    if agent_id:
        cur.execute("SELECT * FROM agent_keys WHERE agent_id = ? ORDER BY created_at", (agent_id,))
    else:
        cur.execute("SELECT * FROM agent_keys ORDER BY created_at")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def get_agent_identity(agent_id: str) -> Dict[str, Any]:
    """Public identity summary used by the Agentic Directory."""
    keys = list_agent_keys(agent_id)
    active = [k for k in keys if k["status"] == "ACTIVE"]
    return {
        "cryptographic_identity": "registered" if keys else "none",
        "active_keys": [{"key_id": k["key_id"], "label": k["label"]} for k in active],
        "key_status": (active and "ACTIVE") or (keys and keys[-1]["status"]) or "UNREGISTERED",
    }


# ----------------------------------------------------------------------------
# Verification
# ----------------------------------------------------------------------------
def _fail(code: str, reason: str, agent_id: str = "", key_id: str = "") -> AuthResult:
    return AuthResult(ok=False, code=code, reason=reason, agent_id=agent_id, key_id=key_id)


def verify_signed_request(
    method: str,
    path: str,
    body: bytes,
    headers: Mapping[str, str],
    claimed_agent_id: str,
    now: Optional[float] = None,
) -> AuthResult:
    """Verifies an agent-signed request and consumes its nonce (replay protection)."""
    h = {k.lower(): v for k, v in headers.items()}
    key_id = h.get(H_KEY_ID, "")
    timestamp = h.get(H_TIMESTAMP, "")
    nonce = h.get(H_NONCE, "")
    signature_b64 = h.get(H_SIGNATURE, "")

    if not (key_id and timestamp and nonce and signature_b64):
        return _fail("MISSING_SIGNATURE",
                     "Missing agent signature headers (X-Agent-Key-Id, X-Agent-Timestamp, X-Agent-Nonce, X-Agent-Signature).",
                     claimed_agent_id)
    if len(nonce) < 8 or len(nonce) > 128:
        return _fail("BAD_NONCE", "Nonce must be 8-128 characters.", claimed_agent_id, key_id)

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM agent_keys WHERE key_id = ?", (key_id,))
        key_row = cur.fetchone()
        if not key_row:
            return _fail("UNKNOWN_KEY", "Unknown agent key.", claimed_agent_id, key_id)
        if key_row["status"] != "ACTIVE":
            return _fail("KEY_" + key_row["status"], f"Agent key is {key_row['status'].lower()}.", claimed_agent_id, key_id)
        if key_row["agent_id"] != claimed_agent_id:
            return _fail("AGENT_KEY_MISMATCH", "Signing key does not belong to the claimed agent_id (identity spoofing attempt).",
                         claimed_agent_id, key_id)

        # Freshness
        try:
            ts = float(timestamp)
        except ValueError:
            return _fail("BAD_TIMESTAMP", "Timestamp must be unix seconds.", claimed_agent_id, key_id)
        now_ts = time.time() if now is None else now
        if abs(now_ts - ts) > clock_skew_seconds():
            return _fail("STALE_TIMESTAMP", f"Request timestamp outside the {clock_skew_seconds()}s allowed window.", claimed_agent_id, key_id)

        # Signature (verified BEFORE the nonce is consumed, so an attacker cannot
        # burn a victim's nonces with garbage requests).
        digest = body_digest(body)
        message = canonical_string(method, path, digest, key_id, timestamp, nonce).encode()
        try:
            signature = base64.b64decode(signature_b64, validate=True)
            pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(key_row["public_key_b64"]))
            pub.verify(signature, message)
        except (InvalidSignature, binascii.Error, ValueError):
            return _fail("BAD_SIGNATURE", "Signature verification failed.", claimed_agent_id, key_id)

        # Replay protection: nonce is single-use per key.
        try:
            cur.execute("INSERT INTO agent_nonces (key_id, nonce, seen_at) VALUES (?, ?, ?)", (key_id, nonce, now_ts))
            cur.execute("DELETE FROM agent_nonces WHERE seen_at < ?", (now_ts - 2 * clock_skew_seconds(),))
            conn.commit()
        except sqlite3.IntegrityError:
            return _fail("REPLAYED_NONCE", "Nonce already used - replayed request rejected.", claimed_agent_id, key_id)
    finally:
        conn.close()

    return AuthResult(
        ok=True,
        agent_id=claimed_agent_id,
        key_id=key_id,
        proof={
            "scheme": CANONICAL_VERSION,
            "key_id": key_id,
            "method": method.upper(),
            "path": path,
            "body_sha256": digest,
            "timestamp": timestamp,
            "nonce": nonce,
            "signature": signature_b64,
        },
    )


def reverify_proof(proof: Dict[str, Any]) -> Dict[str, Any]:
    """
    Offline re-verification of a stored proof (used by dispute evidence packs).
    Does NOT check freshness/nonce - only that the signature is valid for the
    stored canonical string under the registered public key.
    """
    if not proof:
        return {"valid": False, "reason": "No signature proof recorded for this request."}
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM agent_keys WHERE key_id = ?", (proof.get("key_id", ""),))
    row = cur.fetchone()
    conn.close()
    if not row:
        return {"valid": False, "reason": "Signing key not found in registry."}
    try:
        msg = canonical_string(proof["method"], proof["path"], proof["body_sha256"], proof["key_id"],
                               proof["timestamp"], proof["nonce"]).encode()
        Ed25519PublicKey.from_public_bytes(base64.b64decode(row["public_key_b64"])).verify(
            base64.b64decode(proof["signature"]), msg)
        return {"valid": True, "agent_id": row["agent_id"], "key_id": row["key_id"], "key_status_now": row["status"]}
    except (InvalidSignature, KeyError, ValueError, binascii.Error):
        return {"valid": False, "reason": "Stored signature does not verify."}
