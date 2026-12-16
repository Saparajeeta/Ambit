# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Verifiable Intent Receipts.

Card networks and issuers are converging on one question for agent-initiated payments:
"can you prove *what the human authorised*, *which agent acted*, and *that the cart matches*?"
(Mastercard Agent Pay / Verifiable Intent, Google AP2 mandates, Visa Trusted Agent Protocol.)

A receipt is Ambit's answer in a portable form: a compact JWS (RFC 7515, `alg=EdDSA`) signed by
Ambit's service key, binding together

    buyer instruction (hash)  ->  agent identity (key id)  ->  mandate terms (hash + policy)
        ->  cart (hash)  ->  deterministic decision (risk, liability, who approved)  ->  audit-chain entry

Anyone - an issuer, an acquirer, Razorpay's dispute desk, the merchant's auditor - can verify it
offline with the public key published at `/.well-known/jwks.json`.  No secrets, no API access, no trust in
Ambit's database: if one byte of the receipt changes, verification fails.

The signing key is derived from MANDATE_SECRET_KEY unless AMBIT_ATTESTATION_KEY_B64 supplies a dedicated
32-byte Ed25519 seed (recommended in production, so it can be rotated independently and held in a KMS/HSM).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from audit.logger import get_chat_history, get_connection, get_pending_approval
from identity import agents, mandates
from payments import lifecycle

SCHEMA = "ambit.verifiable-intent/v1"
ISSUER = "ambit"


# ---------------------------------------------------------------------------- keys
def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64u_dec(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _private_key() -> Ed25519PrivateKey:
    dedicated = os.environ.get("AMBIT_ATTESTATION_KEY_B64")
    if dedicated:
        seed = base64.b64decode(dedicated)
        if len(seed) != 32:
            raise RuntimeError("AMBIT_ATTESTATION_KEY_B64 must decode to exactly 32 bytes")
    else:
        base = os.environ.get("MANDATE_SECRET_KEY", "")
        if not base:
            raise RuntimeError("MANDATE_SECRET_KEY is not configured")
        seed = hmac.new(base.encode(), b"ambit-attestation-ed25519-v1", hashlib.sha256).digest()
    return Ed25519PrivateKey.from_private_bytes(seed)


def _public_raw(pk: Ed25519PublicKey) -> bytes:
    return pk.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def key_id() -> str:
    return "ambit-" + hashlib.sha256(_public_raw(_private_key().public_key())).hexdigest()[:16]


def jwks() -> Dict[str, Any]:
    """Public verification keys in JWK Set form (OKP / Ed25519), consumable by any JOSE library."""
    return {"keys": [{"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "use": "sig", "kid": key_id(),
                      "x": _b64u(_public_raw(_private_key().public_key()))}]}


# ---------------------------------------------------------------------------- build
def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _gating_row(session_id: str) -> Dict[str, Any]:
    conn = get_connection()
    rows = conn.execute("SELECT id, timestamp, details, status, entry_hash FROM logs WHERE session_id = ? AND event_type = 'GATING_CHECK' "
                        "ORDER BY id DESC", (session_id,)).fetchall()
    conn.close()
    for r in rows:
        if r["status"] in ("APPROVED", "PENDING_APPROVAL"):
            try:
                return {"log_id": r["id"], "entry_hash": r["entry_hash"], "details": json.loads(r["details"] or "{}")}
            except json.JSONDecodeError:
                continue
    return {}


def build_payload(order: Dict[str, Any]) -> Dict[str, Any]:
    cart = json.loads(order.get("cart_json") or "[]")
    items = [{"sku": i.get("sku") or i.get("id"), "qty": i.get("quantity", 1), "line_total_inr": i.get("line_total", i.get("price_inr"))}
             for i in cart]
    gating = _gating_row(order["session_id"])
    gd = gating.get("details", {})
    proof = gd.get("agent_proof") or {}
    risk = next((m.group(1) for line in gd.get("decision_trace", []) for m in [re.search(r"Assessed Level: (\w+)", line)] if m), None)

    chat = get_chat_history(order["session_id"])
    first_user = next((c["content"] for c in chat if c["role"] == "user"), None)

    is_agent = bool(order.get("agent_id"))
    mandate_block = None
    principal_id = None
    if order.get("mandate_id"):
        m = mandates.get_mandate(order["mandate_id"])
        if m:
            principal_id = m.get("principal_id")
            policy = mandates.get_policy(m)
            mandate_block = {
                "mandate_id": m["mandate_id"],
                "terms_sha256": _sha({k: m.get(k) for k in ("agent_id", "merchant_id", "allowed_categories", "max_spend_inr",
                                                            "budget_inr", "expires_at", "principal_id", "policy_json")}),
                "per_cart_limit_inr": m["max_spend_inr"], "budget_inr": m.get("budget_inr"), "policy": policy,
            }

    approval = {"type": "POLICY", "approval_id": None, "decided_at": None, "decided_by": None}
    liability = order.get("liability_determination")
    if order.get("approval_id"):
        a = get_pending_approval(order["approval_id"])
        approval = {"type": "BUYER_OTP_STEP_UP" if liability == "USER_STEP_UP_APPROVED" else "MERCHANT_OVERRIDE",
                    "approval_id": order["approval_id"], "decided_at": a.get("decided_at") or a.get("created_at"),
                    "decided_by": a.get("decided_by") or ("merchant_admin" if liability == "MANUAL_OVERRIDE" else None)}

    return {
        "schema": SCHEMA, "iss": ISSUER, "iat": int(datetime.utcnow().timestamp()), "jti": f"rcpt_{uuid.uuid4().hex[:16]}",
        "order": {"order_id": order["order_id"], "merchant_id": order["merchant_id"], "amount_inr": order["amount_inr"],
                  "currency": "INR", "cart_sha256": _sha(items), "items": items},
        "initiator": {"type": "ai_agent" if is_agent else "human", "agent_id": order.get("agent_id") or None,
                      "agent_key_id": proof.get("key_id"), "request_signature_present": bool(proof)},
        "principal": {"principal_id": principal_id} if principal_id else None,
        "mandate": mandate_block,
        "instruction": {"sha256": hashlib.sha256(first_user.encode()).hexdigest() if first_user else None},
        "decision": {"risk_level": risk, "liability": liability, "approval": approval},
        "audit": {"log_id": gating.get("log_id"), "entry_hash": gating.get("entry_hash")},
    }


# ---------------------------------------------------------------------------- sign / verify
def sign_payload(payload: Dict[str, Any]) -> str:
    header = {"alg": "EdDSA", "typ": "ambit-receipt+jws", "kid": key_id()}
    signing_input = _b64u(json.dumps(header, separators=(",", ":"), sort_keys=True).encode()) + "." + \
        _b64u(json.dumps(payload, separators=(",", ":"), sort_keys=True, default=str).encode())
    return signing_input + "." + _b64u(_private_key().sign(signing_input.encode()))


def verify_receipt(jws: str, *, expected_order_id: Optional[str] = None, expected_amount_inr: Optional[int] = None,
                   public_jwks: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Verifies signature (+ optional binding checks). Pass `public_jwks` to verify like an external
    party would, using only the published key set.
    """
    out: Dict[str, Any] = {"valid": False, "reason": "", "payload": None}
    try:
        h64, p64, s64 = jws.split(".")
        header = json.loads(_b64u_dec(h64))
        payload = json.loads(_b64u_dec(p64))
        signature = _b64u_dec(s64)
    except Exception:
        out["reason"] = "Malformed receipt."
        return out
    if header.get("alg") != "EdDSA":
        out["reason"] = "Unsupported algorithm (only EdDSA)."
        return out
    keyset = (public_jwks or jwks())["keys"]
    jwk = next((k for k in keyset if k.get("kid") == header.get("kid")), None)
    if not jwk:
        out["reason"] = f"Unknown signing key {header.get('kid')}."
        return out
    try:
        Ed25519PublicKey.from_public_bytes(_b64u_dec(jwk["x"])).verify(signature, f"{h64}.{p64}".encode())
    except (InvalidSignature, ValueError):
        out["reason"] = "Signature verification failed: the receipt was altered or not issued by Ambit."
        return out
    if payload.get("schema") != SCHEMA:
        out["reason"] = "Unknown receipt schema."
        return out
    mismatches: List[str] = []
    if expected_order_id and payload["order"]["order_id"] != expected_order_id:
        mismatches.append(f"order_id: receipt says {payload['order']['order_id']}")
    if expected_amount_inr is not None and payload["order"]["amount_inr"] != expected_amount_inr:
        mismatches.append(f"amount: receipt says ₹{payload['order']['amount_inr']}, transaction is ₹{expected_amount_inr}")
    out.update(valid=not mismatches, payload=payload, kid=header["kid"],
               reason="; ".join(mismatches) if mismatches else "Signature valid.", binding_mismatches=mismatches)
    return out


# ---------------------------------------------------------------------------- persistence
def issue_for_order(order_id: str) -> str:
    order = lifecycle.get_order(order_id)
    if not order:
        raise KeyError(order_id)
    if order.get("receipt_jws"):
        return order["receipt_jws"]
    jws = sign_payload(build_payload(order))
    conn = get_connection()
    conn.execute("UPDATE orders SET receipt_jws = COALESCE(receipt_jws, ?) WHERE order_id = ?", (jws, order_id))
    conn.commit()
    conn.close()
    return lifecycle.get_order(order_id)["receipt_jws"]
