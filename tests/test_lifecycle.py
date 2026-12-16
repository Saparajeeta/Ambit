"""Payment life-cycle: mandate budgets, idempotent/out-of-order webhooks, refunds, disputes -> trust."""
import pytest

from audit.logger import get_connection
from payments import lifecycle
from tests.helpers import (ADMIN, client, dispute_event, issue_mandate, mandate, order, register_agent,
                           signed_chat, uid, webhook)
from trust.ledger import get_effective_trust_score


@pytest.fixture(autouse=True)
def enforce(monkeypatch):
    monkeypatch.setenv("AMBIT_AGENT_AUTH", "enforce")


def _buy(budget=None, sku="rzp_pos_mini", qty=1, **kw):
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=budget, max_spend=min(20000, budget or 20000))
    r, sess = signed_chat(agent_id, signer, {sku: qty}, mandate_id=mid, **kw)
    data = r.json()
    assert r.status_code == 200 and data["payment_successful"], data
    order_id = data["payment_details"]["id"]
    return agent_id, signer, mid, sess, order_id


# --------------------------------------------------------------------------- order creation
def test_approved_cart_creates_order_record_and_holds_budget():
    agent_id, _, mid, sess, oid = _buy(budget=10000)
    o = order(oid)
    assert o["status"] == "CREATED" and o["amount_inr"] == 2999 and o["agent_id"] == agent_id
    assert o["mandate_id"] == mid and o["budget_state"] == "RESERVED" and o["simulated"] == 1
    m = mandate(mid)
    assert m["reserved_inr"] == 2999 and m["spent_inr"] == 0 and m["remaining_budget_inr"] == 10000 - 2999


def test_retry_of_same_cart_is_idempotent_no_double_hold():
    agent_id, signer, mid, sess, oid = _buy(budget=10000)
    r, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid, session_id=sess)
    assert r.json()["payment_details"]["id"] == oid
    assert mandate(mid)["reserved_inr"] == 2999


def test_different_quantity_is_a_different_cart_not_a_stale_link():
    """Regression: the old cart hash ignored quantity, returning a link for the wrong amount."""
    agent_id, signer, mid, sess, oid = _buy(budget=50000)
    r, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 2}, mandate_id=mid, session_id=sess)
    data = r.json()
    assert data["payment_details"]["id"] != oid
    assert order(data["payment_details"]["id"])["amount_inr"] == 2 * 2999


def test_cart_over_remaining_budget_is_blocked_before_any_order_exists():
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=5000, max_spend=5000)
    r1, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)
    assert r1.json()["payment_successful"]
    r2, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)   # 2999 + 2999 > 5000
    d = r2.json()
    assert d["gating_passed"] is False and d["payment_successful"] is False
    assert "remaining mandate budget" in d["gating_reason"]
    assert mandate(mid)["reserved_inr"] == 2999


def test_revoked_mandate_blocks_instantly():
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=50000)
    assert client.post(f"/admin/mandates/{mid}/revoke", headers=ADMIN, json={"reason": "user withdrew consent"}).status_code == 200
    r, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)
    assert r.json()["gating_passed"] is False and "revoked" in r.json()["gating_reason"]


def test_mandate_budget_cannot_be_tampered_with_in_the_database():
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=3000, max_spend=3000)
    conn = get_connection()
    conn.execute("UPDATE agent_mandates SET budget_inr = 9999999 WHERE mandate_id = ?", (mid,))
    conn.commit(); conn.close()
    r, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)
    assert r.json()["gating_passed"] is False and "signature" in r.json()["gating_reason"].lower()


def test_legacy_v1_mandates_still_verify():
    import hashlib, hmac, json, os
    from datetime import datetime, timedelta
    from identity.mandates import verify_agent_mandate
    agent_id = uid("legacy")
    exp = (datetime.utcnow() + timedelta(hours=1)).isoformat()
    cats = json.dumps(["hardware"])
    sig = hmac.new(os.environ["MANDATE_SECRET_KEY"].encode(), f"{agent_id}merchant_a{cats}5000{exp}".encode(), hashlib.sha256).hexdigest()
    conn = get_connection()
    conn.execute("INSERT INTO agent_mandates (mandate_id, agent_id, merchant_id, allowed_categories, max_spend_inr, issued_at, expires_at, signature) "
                 "VALUES (?,?,?,?,?,?,?,?)", (uid("mand"), agent_id, "merchant_a", cats, 5000, datetime.utcnow().isoformat(), exp, sig))
    conn.commit(); conn.close()
    assert verify_agent_mandate(agent_id, "merchant_a", "", [{"category": "hardware", "price_inr": 100}]) == (True, "")


# --------------------------------------------------------------------------- webhooks
def test_capture_settles_budget_and_duplicate_event_is_acknowledged_not_reprocessed():
    agent_id, _, mid, sess, oid = _buy(budget=10000)
    r = webhook("payment.captured", order_id=oid, payment_id="pay_A1", amount_inr=2999, event_id="evt_cap_1")
    assert r.status_code == 200 and "->PAID" in r.json()["effects"]
    assert order(oid)["status"] == "PAID" and order(oid)["payment_id"] == "pay_A1"
    m = mandate(mid)
    assert m["spent_inr"] == 2999 and m["reserved_inr"] == 0

    dup = webhook("payment.captured", order_id=oid, payment_id="pay_A1", amount_inr=2999, event_id="evt_cap_1")
    assert dup.status_code == 200 and dup.json()["status"] == "duplicate"
    assert mandate(mid)["spent_inr"] == 2999                       # not settled twice

    # Same capture re-sent under a NEW event id (e.g. order.paid after payment.captured) is idempotent too.
    again = webhook("order.paid", order_id=oid, payment_id="pay_A1", event_id="evt_cap_2")
    assert again.status_code == 200
    assert mandate(mid)["spent_inr"] == 2999


def test_out_of_order_delivery_never_regresses_state():
    agent_id, _, mid, sess, oid = _buy(budget=10000)
    webhook("payment.captured", order_id=oid, payment_id="pay_B1", amount_inr=2999)
    late = webhook("payment.authorized", order_id=oid, payment_id="pay_B1")      # arrives AFTER capture
    assert late.status_code == 200
    assert order(oid)["status"] == "PAID"


def test_failed_payment_keeps_order_payable_and_hold_until_expiry():
    agent_id, _, mid, sess, oid = _buy(budget=10000)
    webhook("payment.failed", order_id=oid, payment_id="pay_F1", payment_extra={"error_description": "UPI declined", "status": "failed"})
    o = order(oid)
    assert o["status"] == "ATTEMPTED" and o["failed_attempts"] == 1 and o["last_error"] == "UPI declined"
    assert mandate(mid)["reserved_inr"] == 2999
    webhook("payment.captured", order_id=oid, payment_id="pay_F2", amount_inr=2999)   # customer retried successfully
    assert order(oid)["status"] == "PAID" and mandate(mid)["spent_inr"] == 2999


def test_expiry_releases_the_hold_and_a_late_capture_still_counts_as_spent():
    agent_id, _, mid, sess, oid = _buy(budget=10000)
    conn = get_connection()
    conn.execute("UPDATE orders SET created_at='2000-01-01T00:00:00' WHERE order_id=?", (oid,))
    conn.commit(); conn.close()
    assert lifecycle.expire_stale_orders() >= 1
    assert order(oid)["status"] == "EXPIRED"
    assert mandate(mid)["reserved_inr"] == 0 and mandate(mid)["remaining_budget_inr"] == 10000

    webhook("payment.captured", order_id=oid, payment_id="pay_L1", amount_inr=2999)      # money moved after expiry
    assert order(oid)["status"] == "PAID"
    m = mandate(mid)
    assert m["spent_inr"] == 2999 and m["reserved_inr"] == 0 and m["remaining_budget_inr"] == 10000 - 2999


def test_unknown_order_and_unsupported_events_are_acknowledged():
    r = webhook("payment.captured", order_id="order_not_ours", payment_id="pay_X")
    assert r.status_code == 200 and r.json()["outcome"] == "unknown_order"
    r = webhook("settlement.processed", order_id="whatever")
    assert r.status_code == 200 and r.json()["outcome"] == "ignored"


def test_webhook_with_bad_signature_is_rejected():
    r = client.post("/webhooks/razorpay", content=b'{"event":"payment.captured"}', headers={"X-Razorpay-Signature": "00"})
    assert r.status_code == 400


def test_refund_flow_partial_then_full():
    agent_id, _, mid, sess, oid = _buy(budget=10000)
    assert client.post(f"/admin/orders/{oid}/refund", headers=ADMIN, json={}).status_code == 422   # not paid yet
    webhook("payment.captured", order_id=oid, payment_id="pay_R1", amount_inr=2999)
    r = client.post(f"/admin/orders/{oid}/refund", headers=ADMIN, json={"amount_inr": 1000, "reason": "damaged"})
    assert r.status_code == 200
    assert order(oid)["refund_status"] == "PARTIAL" and order(oid)["refunded_inr"] == 1000
    assert client.post(f"/admin/orders/{oid}/refund", headers=ADMIN, json={"amount_inr": 5000}).status_code == 422
    client.post(f"/admin/orders/{oid}/refund", headers=ADMIN, json={})
    assert order(oid)["refund_status"] == "FULL" and order(oid)["refunded_inr"] == 2999


# --------------------------------------------------------------------------- disputes -> trust
def _score(agent_id):
    return get_effective_trust_score(agent_id, "merchant_a")[0]


def test_dispute_lowers_trust_and_winning_restores_it():
    agent_id, _, mid, sess, oid = _buy(budget=10000)
    webhook("payment.captured", order_id=oid, payment_id="pay_D1", amount_inr=2999)
    before = _score(agent_id)
    r = dispute_event("payment.dispute.created", oid, "pay_D1", amount_inr=2999)
    assert r.status_code == 200
    o = order(oid)
    assert o["dispute_status"] == "OPEN" and o["dispute_reason_code"] == "fraudulent" and o["dispute_trust_level"] == 1
    after = _score(agent_id)
    assert after < before - 20

    dispute_event("payment.dispute.won", oid, "pay_D1")
    assert order(oid)["dispute_status"] == "WON"
    assert _score(agent_id) == pytest.approx(before, abs=0.01)


def test_lost_dispute_hurts_more_and_closed_does_not_overwrite_lost():
    agent_id, _, mid, sess, oid = _buy(budget=10000)
    webhook("payment.captured", order_id=oid, payment_id="pay_D2", amount_inr=2999)
    dispute_event("payment.dispute.created", oid, "pay_D2")
    open_score = _score(agent_id)
    dispute_event("payment.dispute.lost", oid, "pay_D2")
    lost_score = _score(agent_id)
    assert lost_score < open_score - 10
    dispute_event("payment.dispute.closed", oid, "pay_D2")           # arrives after lost
    assert order(oid)["dispute_status"] == "LOST"
    assert _score(agent_id) == pytest.approx(lost_score, abs=0.01)    # no double counting


def test_dispute_events_out_of_order_and_repeated_never_double_penalise():
    agent_id, _, mid, sess, oid = _buy(budget=10000)
    webhook("payment.captured", order_id=oid, payment_id="pay_D3", amount_inr=2999)
    dispute_event("payment.dispute.lost", oid, "pay_D3", event_id="evt_lost")           # lost arrives first
    s1 = _score(agent_id)
    dispute_event("payment.dispute.created", oid, "pay_D3", event_id="evt_created")     # then created
    dispute_event("payment.dispute.under_review", oid, "pay_D3", event_id="evt_rev")
    dispute_event("payment.dispute.lost", oid, "pay_D3", event_id="evt_lost2")          # different id, same meaning
    assert order(oid)["dispute_status"] == "LOST"
    assert _score(agent_id) == pytest.approx(s1, abs=0.01)


def test_disputed_agent_loses_spending_headroom_on_the_next_cart():
    """The point of closing the loop: reputation feeds back into the caps used by the gate."""
    from unittest.mock import patch
    from gating.limits import check_cart_limits
    agent_id, _, mid, sess, oid = _buy(budget=10000)
    webhook("payment.captured", order_id=oid, payment_id="pay_D4", amount_inr=2999)
    cart = [{"id": "x", "sku": "x", "line_total": 20000, "price_inr": 20000, "category": "hardware"}]
    with patch("gating.limits.get_historical_average_amount", return_value=0.0):   # isolate from other tests' history
        state_before, _, _ = check_cart_limits(cart, "merchant_a", uid(), agent_id)
        dispute_event("payment.dispute.created", oid, "pay_D4")
        dispute_event("payment.dispute.lost", oid, "pay_D4")
        state_after, reason, trace = check_cart_limits(cart, "merchant_a", uid(), agent_id)
    assert state_before == "APPROVED"
    order_rank = {"APPROVED": 0, "PENDING_APPROVAL": 1, "BLOCKED": 2}
    assert order_rank[state_after] > order_rank[state_before], (state_before, state_after, trace)


# --------------------------------------------------------------------------- checkout verify / pay page
def test_checkout_signature_verification():
    import hashlib, hmac, os
    from payments.razorpay_client import verify_payment_signature
    secret = os.environ["RAZORPAY_KEY_SECRET"]
    sig = hmac.new(secret.encode(), b"order_1|pay_1", hashlib.sha256).hexdigest()
    assert verify_payment_signature("order_1", "pay_1", sig)
    assert not verify_payment_signature("order_1", "pay_2", sig)
    assert not verify_payment_signature("order_1", "pay_1", "")


def test_payments_verify_endpoint_for_real_and_simulated_orders():
    import hashlib, hmac, os
    # a "real" (non-simulated) order record
    oid, pay = uid("order"), uid("pay")
    lifecycle.create_order_record(order_id=oid, merchant_id="merchant_a", session_id=uid(), agent_id="", actor_type="human", mandate_id="",
                                  amount_inr=500, receipt=uid("r"), simulated=False, cart_items=[])
    sig = hmac.new(os.environ["RAZORPAY_KEY_SECRET"].encode(), f"{oid}|{pay}".encode(), hashlib.sha256).hexdigest()
    ok = client.post("/payments/verify", json={"razorpay_order_id": oid, "razorpay_payment_id": pay, "razorpay_signature": sig}).json()
    assert ok["verified"] is True
    bad = client.post("/payments/verify", json={"razorpay_order_id": oid, "razorpay_payment_id": pay, "razorpay_signature": "deadbeef"}).json()
    assert bad["verified"] is False
    assert client.post("/payments/verify", json={"razorpay_order_id": "nope", "razorpay_payment_id": "p", "razorpay_signature": "s"}).json()["verified"] is False


def test_pay_page_is_not_injectable_and_ignores_url_amount():
    oid = uid("order")
    lifecycle.create_order_record(order_id=oid, merchant_id="merchant_a", session_id=uid(), agent_id="", actor_type="human", mandate_id="",
                                  amount_inr=1234, receipt=uid("r"), simulated=False, cart_items=[])
    page = client.get("/pay", params={"order_id": oid, "amount": 1}).text
    assert '"amount": 123400' in page and oid in page
    assert client.get("/pay", params={"order_id": '";alert(1)//'}).status_code == 404
    mock = client.get("/mock_checkout", params={"id": "<script>alert(1)</script>"}).text
    assert "<script>alert(1)</script>" not in mock and "&lt;script&gt;" in mock
