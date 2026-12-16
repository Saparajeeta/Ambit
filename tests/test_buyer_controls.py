"""Buyer-owned controls (the 'Slice' layer): spending policy, step-up approval, freeze, notifications."""
import hashlib
from datetime import datetime
from unittest.mock import patch

import pytest

from audit.logger import get_connection
from tests.helpers import (ADMIN, client, create_principal, issue_mandate, order, otp_for, register_agent, signed_chat, uid, webhook)

NO_HISTORY = patch("gating.limits.get_historical_average_amount", return_value=0.0)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AMBIT_SIMULATE_NOTIFICATIONS", "true")
    monkeypatch.setenv("AMBIT_AGENT_AUTH", "enforce")
    with NO_HISTORY:
        yield


def _buy(agent_id, signer, mandate_id, sku="rzp_pos_mini", qty=1, **kw):
    r, sess = signed_chat(agent_id, signer, {sku: qty}, mandate_id=mandate_id, **kw)
    return r.json(), sess


def _setup(policy=None, budget=100000, max_spend=50000, categories=("hardware",)):
    pid, ph = create_principal()
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, categories=categories, max_spend=min(max_spend, budget), budget=budget, principal_id=pid, policy=policy)
    return pid, ph, agent_id, signer, mid


# =========================================================================== policy validation
@pytest.mark.parametrize("policy,needle", [
    ({"nonsense": 1}, "unknown policy keys"),
    ({"daily_cap_inr": -5}, "positive integer"),
    ({"max_txn_per_day": True}, "positive integer"),
    ({"allowed_hours_ist": [9, 9]}, "allowed_hours_ist"),
    ({"allowed_hours_ist": [9, 30]}, "allowed_hours_ist"),
    ({"step_up_above_inr": 1000}, "requires a principal_id"),
])
def test_invalid_policies_are_rejected(policy, needle):
    agent_id, _ = register_agent()
    r = issue_mandate(agent_id, policy=policy, expect=422)
    assert needle in r.json()["message"] if "message" in r.json() else needle in r.text


def test_unknown_principal_is_rejected():
    agent_id, _ = register_agent()
    assert issue_mandate(agent_id, principal_id="prin_nope", expect=422).status_code == 422


# =========================================================================== daily cap / txn count / hours
def test_daily_cap_blocks_the_cart_that_would_exceed_it():
    _, _, agent_id, signer, mid = _setup(policy={"daily_cap_inr": 7000})
    assert _buy(agent_id, signer, mid)[0]["gating_passed"]            # 2999
    assert _buy(agent_id, signer, mid, qty=1)[0]["gating_passed"]     # 5998
    d, _ = _buy(agent_id, signer, mid)                                # would be 8997 > 7000
    assert not d["gating_passed"] and "daily cap" in d["gating_reason"] and d["order_id"] == ""


def test_expired_or_failed_orders_do_not_consume_the_daily_cap():
    from payments import lifecycle
    _, _, agent_id, signer, mid = _setup(policy={"daily_cap_inr": 3500})
    d, _ = _buy(agent_id, signer, mid)
    assert d["gating_passed"]
    assert not _buy(agent_id, signer, mid)[0]["gating_passed"]         # cap used by the open order
    lifecycle._transition_to_expired(d["order_id"])
    assert _buy(agent_id, signer, mid)[0]["gating_passed"]             # hold gone -> allowed again


def test_max_transactions_per_day():
    _, _, agent_id, signer, mid = _setup(policy={"max_txn_per_day": 1})
    assert _buy(agent_id, signer, mid)[0]["gating_passed"]
    d, _ = _buy(agent_id, signer, mid)
    assert not d["gating_passed"] and "at most 1 orders per day" in d["gating_reason"]


def test_allowed_hours_in_ist_including_wrap_past_midnight():
    _, _, agent_id, signer, mid = _setup(policy={"allowed_hours_ist": [9, 18]})
    # 04:00 UTC = 09:30 IST -> inside; 20:00 UTC = 01:30 IST -> outside
    with patch("identity.mandates._utcnow", return_value=datetime(2026, 12, 16, 4, 0)):
        assert _buy(agent_id, signer, mid)[0]["gating_passed"]
    with patch("identity.mandates._utcnow", return_value=datetime(2026, 12, 16, 20, 0)):
        d, _ = _buy(agent_id, signer, mid)
        assert not d["gating_passed"] and "only allowed between 09:00 and 18:00 IST" in d["gating_reason"]
    # night-owl window [22, 6) wraps midnight
    _, _, a2, s2, m2 = _setup(policy={"allowed_hours_ist": [22, 6]})
    with patch("identity.mandates._utcnow", return_value=datetime(2026, 12, 16, 20, 0)):   # 01:30 IST
        assert _buy(a2, s2, m2)[0]["gating_passed"]
    with patch("identity.mandates._utcnow", return_value=datetime(2026, 12, 16, 8, 0)):    # 13:30 IST
        assert not _buy(a2, s2, m2)[0]["gating_passed"]


def test_policy_is_bound_into_the_mandate_signature():
    """Raising your own daily cap straight in the database must not work."""
    _, _, agent_id, signer, mid = _setup(policy={"daily_cap_inr": 1000})
    conn = get_connection()
    conn.execute("UPDATE agent_mandates SET policy_json = ? WHERE mandate_id = ?", ('{"daily_cap_inr":999999}', mid))
    conn.commit(); conn.close()
    d, _ = _buy(agent_id, signer, mid)
    assert not d["gating_passed"] and "signature" in d["gating_reason"]


# =========================================================================== step-up approval
def test_step_up_parks_the_cart_and_the_merchant_cannot_override_it():
    pid, ph, agent_id, signer, mid = _setup(policy={"step_up_above_inr": 2000})
    d, _ = _buy(agent_id, signer, mid)                                  # 2999 > 2000
    assert d["step_up_required"] and not d["gating_passed"] and d["order_id"] == "" and d["approval_id"]
    assert "Buyer approval required" in d["gating_reason"]
    r = client.post(f"/admin/approve/{d['approval_id']}", headers=ADMIN)
    assert r.status_code == 409 and "buyer's own step-up" in r.text
    # and it is not in the merchant queue at all
    queue = client.get("/admin/pending-approvals", headers=ADMIN).json()["approvals"]
    assert d["approval_id"] not in [a["approval_id"] for a in queue]
    # buyer sees it
    mine = client.get(f"/principals/{pid}/approvals", headers=ph).json()["approvals"]
    assert [a["approval_id"] for a in mine] == [d["approval_id"]] and "otp_hash" not in mine[0]


def test_below_the_threshold_no_step_up_is_needed():
    _, _, agent_id, signer, mid = _setup(policy={"step_up_above_inr": 5000})
    d, _ = _buy(agent_id, signer, mid)
    assert d["gating_passed"] and not d["step_up_required"] and d["order_id"]


def test_buyer_approves_with_otp_and_the_order_carries_the_proof():
    pid, ph, agent_id, signer, mid = _setup(policy={"step_up_above_inr": 2000}, budget=10000)
    d, _ = _buy(agent_id, signer, mid)
    otp = otp_for(pid, ph, d["approval_id"])
    assert otp and len(otp) == 6
    r = client.post(f"/principals/{pid}/approvals/{d['approval_id']}/decide", headers=ph, json={"approve": True, "otp": otp})
    assert r.status_code == 200, r.text
    oid = r.json()["order_id"]
    o = order(oid)
    assert o["liability_determination"] == "USER_STEP_UP_APPROVED" and o["approval_id"] == d["approval_id"]
    assert o["receipt_jws"]
    from identity import mandates
    assert mandates.get_mandate(mid)["reserved_inr"] == 2999              # budget held on approval, not before
    # one-shot: cannot be replayed
    again = client.post(f"/principals/{pid}/approvals/{d['approval_id']}/decide", headers=ph, json={"approve": True, "otp": otp})
    assert again.status_code == 409


def test_wrong_codes_lock_the_request_after_three_attempts():
    pid, ph, agent_id, signer, mid = _setup(policy={"step_up_above_inr": 2000})
    d, _ = _buy(agent_id, signer, mid)
    otp = otp_for(pid, ph, d["approval_id"])
    wrong = "000000" if otp != "000000" else "111111"
    codes = [client.post(f"/principals/{pid}/approvals/{d['approval_id']}/decide", headers=ph,
                         json={"approve": True, "otp": wrong}).status_code for _ in range(3)]
    assert codes == [403, 403, 403]
    locked = client.post(f"/principals/{pid}/approvals/{d['approval_id']}/decide", headers=ph, json={"approve": True, "otp": otp})
    assert locked.status_code == 423                                       # even the right code is refused now
    assert client.get(f"/principals/{pid}/approvals", headers=ph).json()["approvals"] == []


def test_expired_step_up_cannot_be_approved():
    pid, ph, agent_id, signer, mid = _setup(policy={"step_up_above_inr": 2000})
    d, _ = _buy(agent_id, signer, mid)
    otp = otp_for(pid, ph, d["approval_id"])
    conn = get_connection()
    conn.execute("UPDATE pending_approvals SET otp_expires_at = '2000-01-01T00:00:00' WHERE approval_id = ?", (d["approval_id"],))
    conn.commit(); conn.close()
    r = client.post(f"/principals/{pid}/approvals/{d['approval_id']}/decide", headers=ph, json={"approve": True, "otp": otp})
    assert r.status_code == 410


def test_buyer_can_decline_without_a_code_and_trust_drops():
    pid, ph, agent_id, signer, mid = _setup(policy={"step_up_above_inr": 2000})
    before = client.get(f"/directory/agent/{agent_id}").json()
    d, _ = _buy(agent_id, signer, mid)
    r = client.post(f"/principals/{pid}/approvals/{d['approval_id']}/decide", headers=ph, json={"approve": False})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    after = client.get(f"/directory/agent/{agent_id}").json()
    assert after["network_trust_score"] <= before["network_trust_score"]
    from audit.logger import get_pending_approval
    assert get_pending_approval(d["approval_id"])["status"] == "REJECTED"


def test_principals_are_isolated_from_each_other():
    pid, ph, agent_id, signer, mid = _setup(policy={"step_up_above_inr": 2000})
    other_id, other_headers = create_principal("Mallory")
    d, _ = _buy(agent_id, signer, mid)
    otp = otp_for(pid, ph, d["approval_id"])
    # Mallory authenticates fine as herself but the approval is not hers
    r = client.post(f"/principals/{other_id}/approvals/{d['approval_id']}/decide", headers=other_headers, json={"approve": True, "otp": otp})
    assert r.status_code == 404
    # and cannot use her token on Asha's resources
    assert client.get(f"/principals/{pid}/approvals", headers=other_headers).status_code == 401
    assert client.get(f"/principals/{pid}/approvals").status_code == 401
    assert client.post(f"/principals/{other_id}/mandates/{mid}/revoke", headers=other_headers, json={}).status_code == 404


def test_revoked_mandate_cannot_be_approved_after_the_fact():
    pid, ph, agent_id, signer, mid = _setup(policy={"step_up_above_inr": 2000})
    d, _ = _buy(agent_id, signer, mid)
    otp = otp_for(pid, ph, d["approval_id"])
    assert client.post(f"/principals/{pid}/mandates/{mid}/revoke", headers=ph, json={"reason": "changed my mind"}).status_code == 200
    r = client.post(f"/principals/{pid}/approvals/{d['approval_id']}/decide", headers=ph, json={"approve": True, "otp": otp})
    assert r.status_code == 409 and "revoked" in r.text


# =========================================================================== freeze
def test_freeze_is_an_instant_panic_button_across_all_agents():
    pid, ph, a1, s1, m1 = _setup()
    a2, s2 = register_agent()
    m2 = issue_mandate(a2, max_spend=20000, budget=50000, principal_id=pid)
    assert _buy(a1, s1, m1)[0]["gating_passed"] and _buy(a2, s2, m2)[0]["gating_passed"]
    assert client.post(f"/principals/{pid}/freeze", headers=ph, json={"reason": "lost my phone"}).json()["frozen"] == 1
    for a, s, m in ((a1, s1, m1), (a2, s2, m2)):
        d, _ = _buy(a, s, m)
        assert not d["gating_passed"] and "frozen" in d["gating_reason"]
    client.post(f"/principals/{pid}/unfreeze", headers=ph)
    assert _buy(a1, s1, m1)[0]["gating_passed"]


# =========================================================================== feed / activity / evidence
def test_notifications_and_activity_feed():
    pid, ph, agent_id, signer, mid = _setup(budget=3200, max_spend=3200)
    d, _ = _buy(agent_id, signer, mid)                       # uses 2999 of 3200 -> BUDGET_LOW
    blocked, _ = _buy(agent_id, signer, mid)                 # budget exhausted -> blocked
    assert not blocked["gating_passed"]
    kinds = {n["kind"] for n in client.get(f"/principals/{pid}/notifications", headers=ph).json()["notifications"]}
    assert {"ORDER_CREATED", "BUDGET_LOW", "AGENT_PURCHASE_BLOCKED"} <= kinds
    act = client.get(f"/principals/{pid}/activity", headers=ph).json()["orders"]
    assert [o["order_id"] for o in act] == [d["order_id"]] and act[0]["has_receipt"] == 1
    assert client.post(f"/principals/{pid}/notifications/read", headers=ph).json()["marked_read"] >= 3
    assert client.get(f"/principals/{pid}/notifications", headers=ph, params={"unread_only": True}).json()["notifications"] == []


def test_otp_never_appears_in_the_feed_unless_simulation_is_on(monkeypatch):
    pid, ph, agent_id, signer, mid = _setup(policy={"step_up_above_inr": 2000})
    d, _ = _buy(agent_id, signer, mid)
    monkeypatch.setenv("AMBIT_SIMULATE_NOTIFICATIONS", "false")
    feed = client.get(f"/principals/{pid}/notifications", headers=ph).json()["notifications"]
    assert all("simulated_otp" not in n for n in feed)
    assert "otp" not in client.get(f"/principals/{pid}/approvals", headers=ph).text.lower().replace("otp_expires_at", "").replace("otp_attempts", "")


def test_buyer_step_up_is_the_strongest_dispute_evidence_even_for_an_unsigned_agent(monkeypatch):
    """Explicit buyer consent beats missing agent signature - the 3-D Secure effect."""
    monkeypatch.setenv("AMBIT_AGENT_AUTH", "permissive")
    pid, ph = create_principal()
    agent_id = uid("legacy_bot")                                           # no registered key at all
    mid = issue_mandate(agent_id, max_spend=20000, budget=50000, principal_id=pid, policy={"step_up_above_inr": 2000})
    r, _ = signed_chat_unsigned(agent_id, mid)
    d = r.json()
    assert d["step_up_required"]
    otp = otp_for(pid, ph, d["approval_id"])
    oid = client.post(f"/principals/{pid}/approvals/{d['approval_id']}/decide", headers=ph, json={"approve": True, "otp": otp}).json()["order_id"]
    webhook("payment.captured", order_id=oid, payment_id=f"pay_{uid()}", amount_inr=2999)
    pack = client.get(f"/admin/disputes/{oid}/evidence-pack", headers=ADMIN).json()["body"]
    a = pack["assessment"]
    assert a["evidence_strength"] == "STRONG" and a["recommendation"] == "CONTEST", a
    assert any(f["code"] == "BUYER_CONSENT" and f["passed"] for f in a["factors"])
    assert any(f["code"] == "AGENT_SIGNATURE" and not f["passed"] for f in a["factors"])     # still reported honestly
    assert pack["buyer_consent"]["principal_id"] == pid
    assert pack["verifiable_intent_receipt"]["signature_valid"]
    letter = client.get(f"/admin/disputes/{oid}/evidence-pack", headers=ADMIN, params={"format": "markdown"}).text
    assert "Buyer step-up consent" in letter


def signed_chat_unsigned(agent_id, mandate_id):
    """An unsigned (legacy) agent call, LLM stubbed."""
    import json
    sess = uid("sess")
    llm = {"reasoning": "t", "intent": {"category": "hardware", "max_amount": 10**7},
           "cart_items": [{"sku": "rzp_pos_mini", "quantity": 1}], "reply_to_user": "ok"}
    with patch("main.process_request", return_value=llm):
        r = client.post("/chat", headers={"X-Merchant-Key": "sk_test_merchant_a"},
                        json={"query": "I want a POS", "session_id": sess, "merchant_id": "merchant_a", "actor_type": "ai_buyer",
                              "agent_id": agent_id, "mandate_id": mandate_id})
    return r, sess
