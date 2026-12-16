"""Cart-splitting guard, Razorpay client fail-closed behaviour, dispute evidence packs, MCP guard."""
import copy
import json
from unittest.mock import patch

import pytest

from audit.logger import get_connection
from tests.helpers import (ADMIN, client, dispute_event, issue_mandate, order, register_agent, signed_chat, uid, webhook)


@pytest.fixture(autouse=True)
def enforce(monkeypatch):
    monkeypatch.setenv("AMBIT_AGENT_AUTH", "enforce")


# =========================================================================== cart-splitting
def test_cart_splitting_across_sessions_is_caught_by_agent_identity():
    """
    merchant_b @ trust 50: auto-approve cap 3000, escalation cap 6000.
    Three 1500 carts each pass on their own; together (4500) they must not all auto-approve, and
    rotating session ids must not reset the counter because the identity is the signing key.
    """
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, merchant_id="merchant_b", categories=("banking",), max_spend=2000)
    states = []
    with patch("gating.limits.get_historical_average_amount", return_value=0.0):
        for _ in range(4):
            r, _ = signed_chat(agent_id, signer, {"rzpx_corporate_card_activation": 1}, merchant_id="merchant_b",
                               mandate_id=mid, session_id=uid("rotating"))
            d = r.json()
            states.append("APPROVED" if d["gating_passed"] else ("PENDING" if "Manager review" in d["gating_reason"] else "BLOCKED"))
    assert states[:2] == ["APPROVED", "APPROVED"]          # 1500, 3000 <= 3000 cap
    assert states[2] != "APPROVED", states                  # 4500 > 3000 cumulative -> needs a human
    assert states[3] != "APPROVED", states


def test_cumulative_guard_reports_the_reason():
    from gating.limits import check_cart_limits
    agent_id = uid("cum")
    from payments import lifecycle
    lifecycle.create_order_record(order_id=uid("o"), merchant_id="merchant_b", session_id=uid(), agent_id=agent_id, actor_type="ai_buyer",
                                  mandate_id="", amount_inr=5500, receipt=uid("r"), simulated=True, cart_items=[])
    cart = [{"id": "s", "line_total": 999, "price_inr": 999, "category": "software"}]
    with patch("gating.limits.get_historical_average_amount", return_value=0.0):
        state, reason, trace = check_cart_limits(cart, "merchant_b", uid(), agent_id)
    assert state == "BLOCKED" and "CUMULATIVE_SPEND" in reason


def test_expired_orders_do_not_count_toward_cumulative_spend():
    from audit.logger import get_recent_committed_spend
    from payments import lifecycle
    agent_id = uid("exp")
    oid = uid("o")
    lifecycle.create_order_record(order_id=oid, merchant_id="merchant_b", session_id=uid(), agent_id=agent_id, actor_type="ai_buyer",
                                  mandate_id="", amount_inr=2000, receipt=uid("r"), simulated=True, cart_items=[])
    assert get_recent_committed_spend("", agent_id) == 2000
    lifecycle._transition_to_expired(oid)
    assert get_recent_committed_spend("", agent_id) == 0


# =========================================================================== razorpay client
def test_payment_failure_fails_closed_without_simulation(monkeypatch):
    """Regression: the old client returned a fake *successful* link on any Razorpay error."""
    from payments import razorpay_client as rc
    monkeypatch.setenv("AMBIT_SIMULATE_PAYMENTS", "false")
    with patch.object(rc, "get_client") as gc:
        gc.return_value.order.create.side_effect = RuntimeError("network down")
        ok, order_, err = rc.create_order(1000, "rcpt_1")
    assert ok is False and order_ == {} and "network down" in err


def test_simulation_is_explicit_and_labelled(monkeypatch):
    from payments import razorpay_client as rc
    monkeypatch.setenv("AMBIT_SIMULATE_PAYMENTS", "true")
    with patch.object(rc, "get_client", return_value=None):
        ok, order_, _ = rc.create_order(1000, "rcpt_2")
    assert ok and order_["simulated"] is True and order_["id"].startswith("order_sim_")


def test_real_order_carries_agent_and_mandate_in_notes(monkeypatch):
    from payments import razorpay_client as rc
    monkeypatch.setenv("AMBIT_SIMULATE_PAYMENTS", "false")
    with patch.object(rc, "get_client") as gc:
        gc.return_value.order.create.return_value = {"id": "order_real1"}
        ok, o, _ = rc.create_order(2500, "rcpt_3", {"ambit_agent_id": "a1", "ambit_mandate_id": "m1"})
        sent = gc.return_value.order.create.call_args.kwargs["data"]
    assert ok and not o["simulated"] and sent["amount"] == 250000 and sent["notes"]["ambit_mandate_id"] == "m1"


def test_invalid_amounts_never_reach_razorpay():
    from payments import razorpay_client as rc
    for bad in (0, -5, 10.5, None):
        assert rc.create_order(bad, "r")[0] is False


def test_payment_failure_releases_the_budget_hold(monkeypatch):
    from identity import mandates
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=10000, max_spend=10000)
    with patch("checkout.service.razorpay_client.create_order", return_value=(False, {}, "Razorpay down")):
        r, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)
    d = r.json()
    assert d["payment_successful"] is False and "Razorpay down" in d["payment_error"]
    assert mandates.get_mandate(mid)["reserved_inr"] == 0


# =========================================================================== evidence packs
def _paid_agent_order(**mandate_kw):
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=10000, max_spend=10000, **mandate_kw)
    r, sess = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid, query="I need one mini POS reader for my shop")
    oid = r.json()["payment_details"]["id"]
    webhook("payment.captured", order_id=oid, payment_id=f"pay_{uid()}", amount_inr=2999)
    return agent_id, mid, sess, oid


def _pack(ref):
    r = client.get(f"/admin/disputes/{ref}/evidence-pack", headers=ADMIN)
    assert r.status_code == 200, r.text
    return r.json()


def test_evidence_pack_for_a_clean_agent_order_is_strong_and_sealed():
    agent_id, mid, sess, oid = _paid_agent_order()
    pid = order(oid)["payment_id"]
    dispute_event("payment.dispute.created", oid, pid, amount_inr=2999)
    pack = _pack(pid)                                   # payment id works as a reference too
    a = pack["body"]["assessment"]
    assert a["evidence_strength"] == "STRONG" and a["recommendation"] == "CONTEST", a
    assert all(f["passed"] for f in a["factors"])
    assert pack["body"]["agent_identity"]["signature_reverified_now"]["valid"] is True
    assert pack["body"]["mandate"]["signature_valid"] and pack["body"]["mandate"]["within_per_cart_limit"]
    assert any("mini POS reader" in m["content"] for m in pack["body"]["buyer_communication"])
    assert pack["body"]["dispute"]["status"] == "OPEN" and pack["body"]["dispute"]["respond_by_utc"].startswith("2030")
    assert pack["body"]["audit_chain"]["globally_intact"] is True
    assert any(e["event_type"] == "WEBHOOK_EVENT" for e in pack["body"]["timeline"])


def test_evidence_pack_seal_detects_tampering():
    _, _, _, oid = _paid_agent_order()
    pack = _pack(oid)
    ok = client.post("/admin/evidence-pack/verify", headers=ADMIN, json=pack).json()
    assert ok["valid"] is True
    forged = copy.deepcopy(pack)
    forged["body"]["assessment"]["recommendation"] = "CONTEST"
    forged["body"]["order"]["amount_inr"] = 1
    assert client.post("/admin/evidence-pack/verify", headers=ADMIN, json=forged).json()["valid"] is False


def test_evidence_is_weak_when_the_order_was_not_authorised_by_a_valid_signature_or_mandate():
    """A legacy/unsigned agent order has no signature proof -> an honest 'don't fight this' answer."""
    import os
    from payments import lifecycle
    oid = uid("order")
    lifecycle.create_order_record(order_id=oid, merchant_id="merchant_a", session_id=uid(), agent_id="unsigned_bot", actor_type="ai_buyer",
                                  mandate_id="", amount_inr=2999, receipt=uid("r"), simulated=True,
                                  cart_items=[{"sku": "rzp_pos_mini", "quantity": 1, "price_inr": 2999, "category": "hardware"}])
    webhook("payment.captured", order_id=oid, payment_id=f"pay_{uid()}", amount_inr=2999)
    pack = _pack(oid)
    a = pack["body"]["assessment"]
    assert a["evidence_strength"] == "WEAK" and a["recommendation"] == "ACCEPT_AND_REFUND"
    failed = {f["code"] for f in a["factors"] if not f["passed"]}
    assert {"AGENT_SIGNATURE", "MANDATE_IN_SCOPE"} <= failed


def test_evidence_pack_flags_manual_override_as_moderate():
    from payments import lifecycle
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=50000, max_spend=30000, categories=("hardware",))
    # a 20000 hardware cart exceeds merchant_a's auto cap for a fresh agent -> approval queue
    with patch("gating.limits.get_historical_average_amount", return_value=0.0), \
         patch("gating.limits.get_effective_trust_score", return_value=(20.0, ["[INFO] low trust"])):
        r, sess = signed_chat(agent_id, signer, {"rzp_pos_smart": 1}, mandate_id=mid)
    d = r.json()
    assert d["gating_passed"] is False and d["payment_link_url"].startswith("/admin/approve/")
    appr_id = d["payment_link_url"].rsplit("/", 1)[1]
    approved = client.post(f"/admin/approve/{appr_id}", headers=ADMIN)
    assert approved.status_code == 200, approved.text
    oid = approved.json()["order_id"]
    assert order(oid)["liability_determination"] == "MANUAL_OVERRIDE"
    webhook("payment.captured", order_id=oid, payment_id=f"pay_{uid()}", amount_inr=12500)
    a = _pack(oid)["body"]["assessment"]
    assert a["evidence_strength"] in ("MODERATE", "WEAK")
    assert any(f["code"] == "POLICY_APPROVED" and not f["passed"] for f in a["factors"])


def test_explanation_letter_markdown_and_404():
    _, _, _, oid = _paid_agent_order()
    md = client.get(f"/admin/disputes/{oid}/evidence-pack", headers=ADMIN, params={"format": "markdown"})
    assert md.status_code == 200 and md.text.startswith("# Dispute Response")
    for needle in ("Who placed the order", "Buyer's original instruction", "Decision record", "Checklist", "VALID"):
        assert needle in md.text
    assert client.get("/admin/disputes/order_missing/evidence-pack", headers=ADMIN).status_code == 404


def test_tampering_with_the_audit_log_is_visible_in_the_evidence_pack():
    _, _, sess, oid = _paid_agent_order()
    conn = get_connection()
    conn.execute("UPDATE logs SET reason = 'edited after the fact' WHERE session_id = ? AND event_type = 'GATING_CHECK'", (sess,))
    conn.commit(); conn.close()
    try:
        a = _pack(oid)["body"]["assessment"]
        assert a["recommendation"] == "ACCEPT_AND_REFUND"
        assert any(f["code"] == "AUDIT_CHAIN_INTACT" and not f["passed"] for f in a["factors"])
    finally:
        # restore the chain for the rest of the session (recompute hashes in order)
        _rehash_chain()


def _rehash_chain():
    import hashlib
    conn = get_connection()
    rows = conn.execute("SELECT * FROM logs ORDER BY id").fetchall()
    prev = "GENESIS"
    for r in rows:
        liability = r["liability_determination"] or ""
        h = hashlib.sha256(f"{prev}{r['timestamp']}{r['session_id']}{r['merchant_id']}{r['actor_type']}{r['event_type']}{r['details']}{r['reason']}{r['status']}{r['pii_hash']}{liability}".encode()).hexdigest()
        conn.execute("UPDATE logs SET prev_hash=?, entry_hash=? WHERE id=?", (prev, h, r["id"]))
        prev = h
    conn.commit(); conn.close()


# =========================================================================== MCP guard
def test_mcp_submit_cart_requires_signature_and_runs_the_same_pipeline():
    import mcp_server as m
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=10000, max_spend=10000)
    key = "sk_test_merchant_a"
    session = uid("mcp")
    args = {"skus": ["rzp_pos_mini"], "quantities": None, "merchant_id": "merchant_a", "agent_id": agent_id,
            "session_id": session, "mandate_id": mid}

    # unsigned -> rejected
    out = json.loads(m.submit_cart_impl(["rzp_pos_mini"], "merchant_a", key, agent_id, None, session, mid))
    assert out["status"] == "ERROR" and out["code"] == "MISSING_SIGNATURE"

    # signed -> approved, real order record, budget held
    auth = signer.sign_tool_call("submit_cart", args)
    out = json.loads(m.submit_cart_impl(["rzp_pos_mini"], "merchant_a", key, agent_id, auth, session, mid))
    assert out["status"] == "APPROVED" and out["order_id"] and out["payment_link"]
    assert order(out["order_id"])["actor_type"] == "mcp_agent"
    assert json.loads(m.get_order_status_impl(out["order_id"], "merchant_a", key))["status"] == "CREATED"
    assert "error" in json.loads(m.get_order_status_impl(out["order_id"], "merchant_a", "wrong"))
    assert json.loads(m.get_order_status_impl(out["order_id"], "merchant_b", "sk_test_merchant_b"))["status"] == "ERROR"  # tenant isolation

    # replay of the same signed call -> rejected
    again = json.loads(m.submit_cart_impl(["rzp_pos_mini"], "merchant_a", key, agent_id, auth, session, mid))
    assert again["code"] == "REPLAYED_NONCE"


def test_mcp_arguments_are_bound_to_the_signature_and_catalog_is_authoritative():
    import mcp_server as m
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=10000, max_spend=10000)
    key = "sk_test_merchant_a"
    args = {"skus": ["rzp_pos_mini"], "quantities": None, "merchant_id": "merchant_a", "agent_id": agent_id, "session_id": "s1", "mandate_id": mid}
    auth = signer.sign_tool_call("submit_cart", args)
    # attacker (or buggy agent) swaps the SKU after signing
    out = json.loads(m.submit_cart_impl(["rzp_pos_smart"], "merchant_a", key, agent_id, auth, "s1", mid))
    assert out["code"] == "BAD_SIGNATURE"
    # hallucinated SKU
    auth2 = signer.sign_tool_call("submit_cart", {**args, "skus": ["rzp_fake"]})
    out = json.loads(m.submit_cart_impl(["rzp_fake"], "merchant_a", key, agent_id, auth2, "s1", mid))
    assert out["status"] == "ERROR" and "hallucinated" in out["reason"]


def test_mcp_agent_standing_and_catalog_search():
    import mcp_server as m
    agent_id, _ = register_agent()
    s = json.loads(m.check_agent_standing_impl(agent_id))
    assert s["cryptographic_identity"] == "registered" and s["network_trust_score"] == 50.0
    hits = json.loads(m.search_catalog_impl("pos", "merchant_a", "sk_test_merchant_a"))
    assert hits and all("stock" not in h for h in hits)
    assert "error" in json.loads(m.search_catalog_impl("pos", "merchant_a", "bad"))
