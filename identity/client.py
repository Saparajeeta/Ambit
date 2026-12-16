# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Tiny SDK an AI agent (or its operator) uses to prove who it is to Ambit.

    signer = AgentSigner.generate()                   # once; keep the PEM safe
    register(signer.public_key_b64)                   # operator registers it (admin API)
    body = json.dumps({...}).encode()
    headers = signer.sign("POST", "/chat", body)      # attach to the HTTP request
"""
from __future__ import annotations

import base64
import json
import time
import uuid
from typing import Any, Dict, Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from identity.agents import (
    H_KEY_ID, H_NONCE, H_SIGNATURE, H_TIMESTAMP,
    body_digest, canonical_string, key_id_for_public_key,
)

HEADER_NAMES = {
    H_KEY_ID: "X-Agent-Key-Id",
    H_TIMESTAMP: "X-Agent-Timestamp",
    H_NONCE: "X-Agent-Nonce",
    H_SIGNATURE: "X-Agent-Signature",
}


class AgentSigner:
    def __init__(self, private_key: Ed25519PrivateKey):
        self._sk = private_key
        raw = private_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.public_key_b64 = base64.b64encode(raw).decode()
        self.key_id = key_id_for_public_key(raw)

    @classmethod
    def generate(cls) -> "AgentSigner":
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def from_pem(cls, pem: bytes) -> "AgentSigner":
        return cls(serialization.load_pem_private_key(pem, password=None))

    def to_pem(self) -> bytes:
        return self._sk.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )

    def sign(self, method: str, path: str, body: bytes, timestamp: Optional[float] = None,
             nonce: Optional[str] = None) -> Dict[str, str]:
        ts = str(int(timestamp if timestamp is not None else time.time()))
        nonce = nonce or uuid.uuid4().hex
        msg = canonical_string(method, path, body_digest(body), self.key_id, ts, nonce).encode()
        sig = base64.b64encode(self._sk.sign(msg)).decode()
        return {
            HEADER_NAMES[H_KEY_ID]: self.key_id,
            HEADER_NAMES[H_TIMESTAMP]: ts,
            HEADER_NAMES[H_NONCE]: nonce,
            HEADER_NAMES[H_SIGNATURE]: sig,
        }

    def sign_tool_call(self, tool: str, args: Dict[str, Any]) -> Dict[str, str]:
        """Signs an MCP tool call (canonical JSON of the arguments)."""
        return self.sign("MCP", f"/mcp/tools/{tool}", canonical_json(args))


def canonical_json(args: Dict[str, Any]) -> bytes:
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
