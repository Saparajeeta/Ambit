import json
import time

import pytest

from identity import agents
from identity.client import AgentSigner
from tests.helpers import ADMIN, client, issue_mandate, register_agent, signed_chat, uid


@pytest.fixture(autouse=True)
def enforce(monkeypatch):
    monkeypatch.setenv("AMBIT_AGENT_AUTH", "enforce")


def _verify(signer, agent_id, body=b"{}", **kw):
    headers = signer.sign("POST", "/chat", body, **kw)
    return agents.verify_signed_request("POST", "/chat", body, headers, agent_id)


def test_valid_signature_is_accepted_and_yields_a_proof():
    agent_id, signer = register_agent()
    res = _verify(signer, agent_id)
    assert res.ok and res.key_id == signer.key_id
    assert res.proof["body_sha256"] and res.proof["signature"]
    # The stored proof can be re-verified offline later (dispute evidence).
    assert agents.reverify_proof(res.proof)["valid"] is True


def test_tampered_body_is_rejected():
    agent_id, signer = register_agent()
    headers = signer.sign("POST", "/chat", b'{"query":"buy 1"}')
    res = agents.verify_signed_request("POST", "/chat", b'{"query":"buy 100"}', headers, agent_id)
    assert not res.ok and res.code == "BAD_SIGNATURE"


def test_replayed_nonce_is_rejected_but_only_after_a_valid_first_use():
    agent_id, signer = register_agent()
    headers = signer.sign("POST", "/chat", b"{}", nonce="nonce-0001-abcdef")
    assert agents.verify_signed_request("POST", "/chat", b"{}", headers, agent_id).ok
    again = agents.verify_signed_request("POST", "/chat", b"{}", headers, agent_id)
    assert not again.ok and again.code == "REPLAYED_NONCE"


def test_garbage_request_cannot_burn_a_victims_nonce():
    agent_id, signer = register_agent()
    forged = signer.sign("POST", "/chat", b"{}", nonce="victim-nonce-123")
    forged["X-Agent-Signature"] = "AAAA" + forged["X-Agent-Signature"][4:]
    assert agents.verify_signed_request("POST", "/chat", b"{}", forged, agent_id).code == "BAD_SIGNATURE"
    # the legitimate request with the same nonce still works
    ok = signer.sign("POST", "/chat", b"{}", nonce="victim-nonce-123")
    assert agents.verify_signed_request("POST", "/chat", b"{}", ok, agent_id).ok


def test_stale_timestamp_is_rejected():
    agent_id, signer = register_agent()
    assert _verify(signer, agent_id, timestamp=time.time() - 3600).code == "STALE_TIMESTAMP"
    assert _verify(signer, agent_id, timestamp=time.time() + 3600).code == "STALE_TIMESTAMP"


def test_identity_spoofing_is_rejected():
    """Attacker holds a registered key but claims to be a different, reputable agent."""
    victim_id, _ = register_agent()
    _, attacker_signer = register_agent()
    res = _verify(attacker_signer, victim_id)
    assert not res.ok and res.code == "AGENT_KEY_MISMATCH"


def test_unregistered_key_is_rejected():
    res = _verify(AgentSigner.generate(), "ghost_agent")
    assert res.code == "UNKNOWN_KEY"


def test_missing_headers():
    res = agents.verify_signed_request("POST", "/chat", b"{}", {}, "someone")
    assert res.code == "MISSING_SIGNATURE"


def test_kill_switch_suspends_all_keys_and_reactivation_restores():
    agent_id, signer = register_agent()
    assert _verify(signer, agent_id).ok
    r = client.post(f"/admin/agents/{agent_id}/status", headers=ADMIN, json={"status": "SUSPENDED", "reason": "anomaly"})
    assert r.status_code == 200 and r.json()["keys_updated"] == 1
    assert _verify(signer, agent_id).code == "KEY_SUSPENDED"
    client.post(f"/admin/agents/{agent_id}/status", headers=ADMIN, json={"status": "ACTIVE"})
    assert _verify(signer, agent_id).ok
    client.post(f"/admin/agents/{agent_id}/status", headers=ADMIN, json={"status": "REVOKED"})
    assert _verify(signer, agent_id).code == "KEY_REVOKED"


def test_cannot_register_same_key_for_two_agents():
    _, signer = register_agent()
    r = client.post("/admin/agents/register", headers=ADMIN,
                    json={"agent_id": uid("other"), "public_key_b64": signer.public_key_b64})
    assert r.status_code == 422


def test_register_rejects_malformed_keys():
    for bad in ("not-base64!!", "AAAA"):
        r = client.post("/admin/agents/register", headers=ADMIN, json={"agent_id": "x", "public_key_b64": bad})
        assert r.status_code == 422


def test_admin_endpoints_require_the_admin_token():
    assert client.get("/admin/agents").status_code == 401
    assert client.get("/admin/orders", headers={"X-Admin-Token": "wrong"}).status_code == 401


# ------------------------------------------------------------------ /chat integration
def test_chat_enforce_mode_rejects_unsigned_agent():
    agent_id, _ = register_agent()
    r = client.post("/chat", json={"query": "buy", "session_id": uid(), "merchant_id": "merchant_a",
                                   "actor_type": "ai_buyer", "agent_id": agent_id},
                    headers={"X-Merchant-Key": "sk_test_merchant_a"})
    assert r.status_code == 401 and "MISSING_SIGNATURE" in r.json()["detail"]


def test_chat_enforce_mode_rejects_agent_actor_without_agent_id():
    r = client.post("/chat", json={"query": "buy", "session_id": uid(), "merchant_id": "merchant_a", "actor_type": "ai_buyer"},
                    headers={"X-Merchant-Key": "sk_test_merchant_a"})
    assert r.status_code == 401


def test_chat_signed_agent_succeeds_and_proof_lands_in_audit_chain():
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id)
    r, sess = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)
    assert r.status_code == 200, r.text
    assert r.json()["gating_passed"] is True and r.json()["payment_successful"] is True
    from audit.logger import get_connection
    conn = get_connection()
    row = conn.execute("SELECT details FROM logs WHERE session_id=? AND event_type='GATING_CHECK'", (sess,)).fetchone()
    conn.close()
    proof = json.loads(row["details"])["agent_proof"]
    assert proof["key_id"] == signer.key_id


def test_chat_body_tampering_after_signing_is_rejected():
    agent_id, signer = register_agent()
    r, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, tamper_body=True)
    assert r.status_code == 401 and "BAD_SIGNATURE" in r.json()["detail"]


def test_chat_replay_of_a_signed_request_is_rejected():
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id)
    r1, sess = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid, nonce="replay-nonce-0001")
    assert r1.status_code == 200
    r2, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid, nonce="replay-nonce-0001", session_id=sess)
    assert r2.status_code == 401 and "REPLAYED_NONCE" in r2.json()["detail"]


def test_chat_suspended_agent_is_blocked_immediately():
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id)
    client.post(f"/admin/agents/{agent_id}/status", headers=ADMIN, json={"status": "SUSPENDED"})
    r, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)
    assert r.status_code == 401 and "KEY_SUSPENDED" in r.json()["detail"]


def test_chat_permissive_mode_still_allows_legacy_unsigned_agents(monkeypatch):
    monkeypatch.setenv("AMBIT_AGENT_AUTH", "permissive")
    from unittest.mock import patch
    llm = {"reasoning": "", "intent": {}, "cart_items": [], "reply_to_user": "hi"}
    with patch("main.process_request", return_value=llm):
        r = client.post("/chat", json={"query": "hi", "session_id": uid(), "merchant_id": "merchant_a", "agent_id": "legacy"},
                        headers={"X-Merchant-Key": "sk_test_merchant_a"})
    assert r.status_code == 200
