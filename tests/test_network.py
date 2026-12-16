"""Verifiable receipts, signed merchant webhooks, circuit breaker, reconciliation, insights."""
import base64
import hashlib
import json
import time
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from attestation import receipts
from audit.logger import get_connection
from insights.service import build_insights, classify_block
from notifications import service as notify
from payments import lifecycle, reconcile
from tests.helpers import (ADMIN, client, dispute_event, issue_mandate, order, register_agent, signed_chat, uid, webhook)

MERCHANT_KEY = {"merchant_a": "sk_test_merchant_a", "merchant_b": "sk_test_merchant_b"}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AMBIT_AGENT_AUTH", "enforce")
    with patch("gating.limits.get_historical_average_amount", return_value=0.0):
        yield


def _paid_order(query="Need a mini POS reader for my cafe", amount=2999, sku="rzp_pos_mini", **kw):
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=100000, max_spend=50000)
    r, sess = signed_chat(agent_id, signer, {sku: 1}, mandate_id=mid, query=query, **kw)
    d = r.json()
    assert d["gating_passed"], d
    return agent_id, signer, mid, sess, d["order_id"], d


# =========================================================================== receipts
def test_every_agent_order_gets_a_signed_verifiable_intent_receipt():
    agent_id, signer, mid, sess, oid, chat = _paid_order()
    jws = chat["verifiable_receipt"]
    assert jws and jws == order(oid)["receipt_jws"]
    v = receipts.verify_receipt(jws, expected_order_id=oid, expected_amount_inr=2999)
    assert v["valid"], v
    p = v["payload"]
    assert p["initiator"] == {"type": "ai_agent", "agent_id": agent_id, "agent_key_id": signer.key_id, "request_signature_present": True}
    assert p["instruction"]["sha256"] == hashlib.sha256(b"Need a mini POS reader for my cafe").hexdigest()
    assert p["mandate"]["mandate_id"] == mid and p["mandate"]["per_cart_limit_inr"] == 50000
    assert p["decision"]["approval"]["type"] == "POLICY" and p["decision"]["risk_level"] == "LOW"
    assert p["order"]["items"][0]["sku"] == "rzp_pos_mini" and p["order"]["cart_sha256"]
    assert p["audit"]["entry_hash"]                                    # ties the receipt to the hash chain


def test_receipt_verifies_offline_using_only_the_published_jwks():
    *_, oid, chat = _paid_order()
    jwks = client.get("/.well-known/jwks.json").json()
    assert jwks["keys"][0]["kty"] == "OKP" and jwks["keys"][0]["crv"] == "Ed25519"
    assert receipts.verify_receipt(chat["verifiable_receipt"], public_jwks=jwks)["valid"]
    # a stranger's key does not verify it
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    raw = Ed25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    other = {"keys": [{**jwks["keys"][0], "x": base64.urlsafe_b64encode(raw).rstrip(b"=").decode()}]}
    assert not receipts.verify_receipt(chat["verifiable_receipt"], public_jwks=other)["valid"]


def test_tampering_with_any_receipt_field_is_detected():
    *_, oid, chat = _paid_order()
    h, p, s = chat["verifiable_receipt"].split(".")
    payload = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    payload["order"]["amount_inr"] = 1
    forged_p = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()).rstrip(b"=").decode()
    v = client.post("/receipts/verify", json={"receipt": f"{h}.{forged_p}.{s}"}).json()
    assert v["valid"] is False and "altered" in v["reason"]
    assert client.post("/receipts/verify", json={"receipt": "garbage"}).json()["valid"] is False
    # algorithm-confusion attempt ("alg": "none")
    none_h = base64.urlsafe_b64encode(b'{"alg":"none","kid":"x"}').rstrip(b"=").decode()
    assert not client.post("/receipts/verify", json={"receipt": f"{none_h}.{p}."}).json()["valid"]


def test_receipt_binding_checks_catch_an_issuer_side_mismatch():
    *_, oid, chat = _paid_order()
    good = client.post("/receipts/verify", json={"receipt": chat["verifiable_receipt"], "expected_order_id": oid, "expected_amount_inr": 2999}).json()
    assert good["valid"]
    bad = client.post("/receipts/verify", json={"receipt": chat["verifiable_receipt"], "expected_amount_inr": 99999}).json()
    assert bad["valid"] is False and "receipt says ₹2999" in bad["reason"]
    assert not client.post("/receipts/verify", json={"receipt": chat["verifiable_receipt"], "expected_order_id": "order_other"}).json()["valid"]


def test_receipt_endpoint_enforces_tenancy():
    *_, oid, chat = _paid_order()
    assert client.get(f"/orders/{oid}/receipt").status_code == 401
    assert client.get(f"/orders/{oid}/receipt", headers={"X-Merchant-Key": MERCHANT_KEY["merchant_b"]}).status_code == 401
    ok = client.get(f"/orders/{oid}/receipt", headers={"X-Merchant-Key": MERCHANT_KEY["merchant_a"]})
    assert ok.status_code == 200 and ok.json()["verification"]["valid"]
    assert client.get(f"/orders/{oid}/receipt", headers=ADMIN).status_code == 200
    assert client.get("/orders/order_missing/receipt", headers=ADMIN).status_code == 404


def test_receipt_is_issued_once_and_is_stable():
    *_, oid, chat = _paid_order()
    assert receipts.issue_for_order(oid) == chat["verifiable_receipt"] == receipts.issue_for_order(oid)


def test_dedicated_attestation_key_overrides_the_derived_one(monkeypatch):
    before = receipts.key_id()
    monkeypatch.setenv("AMBIT_ATTESTATION_KEY_B64", base64.b64encode(b"\x07" * 32).decode())
    assert receipts.key_id() != before
    monkeypatch.setenv("AMBIT_ATTESTATION_KEY_B64", base64.b64encode(b"\x07" * 5).decode())
    with pytest.raises(RuntimeError):
        receipts.key_id()


# =========================================================================== merchant webhooks + outbox
def test_webhook_url_ssrf_guard(monkeypatch):
    monkeypatch.delenv("AMBIT_ALLOW_INSECURE_WEBHOOKS", raising=False)
    for bad in ("http://example.com/hook", "https://127.0.0.1/hook", "https://169.254.169.254/latest/meta-data",
                "https://10.0.0.5/x", "https://user:pw@example.com/x", "ftp://example.com", "not a url"):
        r = client.post("/admin/webhooks", headers=ADMIN, json={"merchant_id": "merchant_a", "url": bad})
        assert r.status_code == 422, bad
    assert client.post("/admin/webhooks", headers=ADMIN, json={"merchant_id": "nope", "url": "https://example.com"}).status_code == 404


def _register_hook(monkeypatch, merchant="merchant_a"):
    monkeypatch.setenv("AMBIT_ALLOW_INSECURE_WEBHOOKS", "true")
    r = client.post("/admin/webhooks", headers=ADMIN, json={"merchant_id": merchant, "url": "http://merchant.test/ambit"})
    assert r.status_code == 200, r.text
    return r.json()["signing_secret"]


def test_signed_delivery_with_reference_verifier(monkeypatch):
    secret = _register_hook(monkeypatch)
    notify.flush_outbox(sender=lambda *a: 200)                               # drain anything queued by earlier tests
    *_, oid, _ = _paid_order()
    seen = []
    stats = notify.flush_outbox(sender=lambda url, headers, body: seen.append((url, headers, body)) or 204)
    assert stats["delivered"] >= 1 and stats["failed"] == 0
    url, headers, body = next(x for x in seen if json.loads(x[2])["data"].get("order_id") == oid)
    assert url == "http://merchant.test/ambit" and headers["X-Ambit-Event"] == "ORDER_CREATED"
    assert notify.verify_signature(secret, headers["X-Ambit-Signature"], body)
    assert not notify.verify_signature(secret, headers["X-Ambit-Signature"], body + b" ")           # tampered
    assert not notify.verify_signature("whsec_wrong", headers["X-Ambit-Signature"], body)           # wrong secret
    old = headers["X-Ambit-Signature"]
    assert not notify.verify_signature(secret, old, body, now=time.time() + 3600)                   # replay window
    assert not notify.verify_signature(secret, "garbage", body)


def test_outbox_retries_with_backoff_then_gives_up(monkeypatch):
    _register_hook(monkeypatch, "merchant_b")
    notify.flush_outbox(sender=lambda *a: 200)
    nid = notify.notify_merchant("merchant_b", "TEST_EVENT", "t", {"n": 1})
    t = datetime.utcnow()
    calls = []

    def failing(url, headers, body):
        calls.append(1)
        raise ConnectionError("merchant server down")

    row = lambda: next(n for n in notify.list_feed("merchant", "merchant_b") if n["id"] == nid)
    s = notify.flush_outbox(sender=failing, now=t)
    assert s["retry_scheduled"] == 1 and row()["attempts"] == 1 and "ConnectionError" in row()["last_error"]
    assert notify.flush_outbox(sender=failing, now=t)["attempted"] == 0                 # not due yet (backoff)
    for i in range(2, notify.MAX_ATTEMPTS + 1):
        t += timedelta(hours=2)
        notify.flush_outbox(sender=failing, now=t)
    assert row()["delivery_status"] == "FAILED" and row()["attempts"] == notify.MAX_ATTEMPTS
    t += timedelta(hours=2)
    assert notify.flush_outbox(sender=failing, now=t)["attempted"] == 0                 # terminal: never retried again


def test_non_2xx_is_a_failure_and_later_success_marks_delivered(monkeypatch):
    _register_hook(monkeypatch, "merchant_b")
    notify.flush_outbox(sender=lambda *a: 200)
    nid = notify.notify_merchant("merchant_b", "TEST_EVENT", "t", {"n": 2})
    t = datetime.utcnow()
    assert notify.flush_outbox(sender=lambda *a: 500, now=t)["retry_scheduled"] == 1
    assert notify.flush_outbox(sender=lambda *a: 200, now=t + timedelta(hours=1))["delivered"] == 1
    assert next(n for n in notify.list_feed("merchant", "merchant_b") if n["id"] == nid)["delivery_status"] == "DELIVERED"


def test_merchants_without_an_endpoint_still_get_a_feed():
    nid = notify.notify_merchant("merchant_b", "X", "t", {})
    feed = client.get("/admin/notifications", headers=ADMIN, params={"merchant_id": "merchant_b"}).json()["notifications"]
    assert any(n["id"] == nid for n in feed)


def test_payment_and_dispute_events_reach_the_merchant():
    agent_id, signer, mid, sess, oid, _ = _paid_order()
    pid = f"pay_{uid()}"
    webhook("payment.captured", order_id=oid, payment_id=pid, amount_inr=2999)
    dispute_event("payment.dispute.created", oid, pid, amount_inr=2999)
    kinds = [n["kind"] for n in notify.list_feed("merchant", "merchant_a", 200) if n["payload"].get("order_id") == oid]
    assert {"ORDER_CREATED", "PAYMENT_CAPTURED", "DISPUTE_UPDATED"} <= set(kinds)


# =========================================================================== circuit breaker
def test_agent_is_auto_suspended_after_repeated_lost_disputes():
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=100000, max_spend=50000)
    oids = []
    for _ in range(2):
        r, _s = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)
        oids.append(r.json()["order_id"])
    first_pid = f"pay_{uid()}"
    webhook("payment.captured", order_id=oids[0], payment_id=first_pid, amount_inr=2999)
    dispute_event("payment.dispute.lost", oids[0], first_pid, dispute_id="d1", amount_inr=2999)
    keys = lambda: {k["status"] for k in client.get("/admin/agents", headers=ADMIN).json()["keys"] if k["agent_id"] == agent_id}
    assert keys() == {"ACTIVE"}                                                    # one loss is tolerated
    second_pid = f"pay_{uid()}"
    webhook("payment.captured", order_id=oids[1], payment_id=second_pid, amount_inr=2999)
    dispute_event("payment.dispute.lost", oids[1], second_pid, dispute_id="d2", amount_inr=2999)
    assert keys() == {"SUSPENDED"}
    r, _s = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)
    assert r.status_code == 401 and "SUSPENDED" in r.text.upper()
    kinds = [n["kind"] for n in notify.list_feed("merchant", "merchant_a", 200)]
    assert "AGENT_AUTO_SUSPENDED" in kinds
    # replaying the same lost-dispute webhook does not re-trigger anything
    assert dispute_event("payment.dispute.lost", oids[1], second_pid, dispute_id="d2", amount_inr=2999).status_code == 200


def test_circuit_breaker_can_be_disabled(monkeypatch):
    monkeypatch.setenv("AMBIT_AUTO_SUSPEND_LOST_DISPUTES", "0")
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=100000, max_spend=50000)
    for i in range(3):
        r, _s = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)
        oid, pid = r.json()["order_id"], f"pay_{uid()}"
        webhook("payment.captured", order_id=oid, payment_id=pid, amount_inr=2999)
        dispute_event("payment.dispute.lost", oid, pid, dispute_id=f"d{i}", amount_inr=2999)
    assert {k["status"] for k in client.get("/admin/agents", headers=ADMIN).json()["keys"] if k["agent_id"] == agent_id} == {"ACTIVE"}


# =========================================================================== reconciliation
def _payment(order_id, amount_inr, status="captured", pid=None, refunded=0, notes=None):
    return {"id": pid or f"pay_{uid()}", "order_id": order_id, "amount": amount_inr * 100, "status": status,
            "amount_refunded": refunded * 100, "method": "upi", "notes": notes or {}}


def _open_order():
    agent_id, signer, mid, sess, oid, _ = _paid_order()
    return oid, mid


def test_missed_capture_webhook_is_detected_and_healed_idempotently():
    oid, mid = _open_order()
    from identity import mandates
    assert mandates.get_mandate(mid)["reserved_inr"] == 2999
    p = _payment(oid, 2999)
    dry = reconcile.reconcile([p])
    assert dry["by_type"] == {"MISSED_CAPTURE": 1} and not dry["clean"] and order(oid)["status"] == "CREATED"
    healed = reconcile.reconcile([p], auto_heal=True)
    assert healed["findings_healed"] == 1 and healed["clean"]
    assert order(oid)["status"] == "PAID" and order(oid)["payment_id"] == p["id"]
    m = mandates.get_mandate(mid)
    assert m["reserved_inr"] == 0 and m["spent_inr"] == 2999                      # budget settled through the real state machine
    assert reconcile.reconcile([p], auto_heal=True)["findings_total"] == 0        # second run: nothing left to do


def test_amount_mismatch_is_critical_and_never_auto_healed():
    oid, _ = _open_order()
    rep = reconcile.reconcile([_payment(oid, 1)], auto_heal=True)
    f = rep["findings"][0]
    assert f["type"] == "AMOUNT_MISMATCH" and f["severity"] == "CRITICAL" and not f["healed"]
    assert order(oid)["status"] == "CREATED"


def test_duplicate_captures_are_flagged():
    oid, _ = _open_order()
    rep = reconcile.reconcile([_payment(oid, 2999), _payment(oid, 2999)])
    assert "DUPLICATE_CAPTURE" in rep["by_type"]


def test_refund_mismatch_heals_through_the_refund_path():
    oid, _ = _open_order()
    pid = f"pay_{uid()}"
    webhook("payment.captured", order_id=oid, payment_id=pid, amount_inr=2999)
    rep = reconcile.reconcile([_payment(oid, 2999, pid=pid, refunded=1000)], auto_heal=True)
    assert rep["by_type"] == {"REFUND_MISMATCH": 1} and rep["findings"][0]["healed"]
    o = order(oid)
    assert o["refunded_inr"] == 1000 and o["refund_status"] == "PARTIAL"
    assert reconcile.reconcile([_payment(oid, 2999, pid=pid, refunded=1000)], auto_heal=True)["findings_total"] == 0


def test_paid_without_capture_requires_a_declared_complete_export():
    oid = uid("order_real")
    lifecycle.create_order_record(order_id=oid, merchant_id="merchant_a", session_id=uid(), agent_id="", actor_type="human",
                                  mandate_id="", amount_inr=500, receipt=uid("r"), simulated=False, cart_items=[])
    webhook("payment.captured", order_id=oid, payment_id=f"pay_{uid()}", amount_inr=500)
    since = (datetime.utcnow() - timedelta(minutes=5)).isoformat()
    assert reconcile.reconcile([])["findings_total"] == 0                          # an unqualified empty export proves nothing
    rep = reconcile.reconcile([], export_is_complete_since=since)
    assert any(f["type"] == "PAID_WITHOUT_CAPTURE" and f["order_id"] == oid and f["severity"] == "CRITICAL" for f in rep["findings"])
    assert reconcile.reconcile([_payment(oid, 500)], export_is_complete_since=since)["findings_total"] == 0


def test_payment_with_ambit_notes_but_no_local_order_is_flagged_but_foreign_payments_are_ignored():
    rep = reconcile.reconcile([_payment("order_ghost1", 100, notes={"ambit_agent_id": "x"}),
                               _payment("order_other_business", 100, notes={"sku": "shirt"})])
    assert rep["by_type"] == {"UNKNOWN_AMBIT_PAYMENT": 1}


def test_reconciliation_endpoint_and_simulation_guard():
    oid, _ = _open_order()
    r = client.post("/admin/reconciliation/run", headers=ADMIN, json={"payments": [_payment(oid, 2999)], "auto_heal": True})
    assert r.status_code == 200 and r.json()["findings_healed"] == 1
    # no export + simulation mode -> refuse rather than report "all clear"
    with patch("payments.razorpay_client.get_client", return_value=None):
        r = client.post("/admin/reconciliation/run", headers=ADMIN, json={})
    assert r.status_code == 400 and "simulation" in r.text.lower()
    assert client.post("/admin/reconciliation/run", json={"payments": []}).status_code in (401, 403)


def test_live_fetch_paginates_and_feeds_the_reconciler():
    from unittest.mock import MagicMock
    oid, _ = _open_order()
    pages = [{"items": [_payment(f"order_x{i}", 10) for i in range(100)]}, {"items": [_payment(oid, 2999)]}]
    fake = MagicMock()
    fake.payment.all.side_effect = pages
    with patch("payments.razorpay_client.get_client", return_value=fake):
        r = client.post("/admin/reconciliation/run", headers=ADMIN, json={"auto_heal": True, "from_ts": 1, "to_ts": 2})
    assert r.status_code == 200 and r.json()["payments_examined"] == 101 and r.json()["findings_healed"] == 1
    assert fake.payment.all.call_args_list[1].args[0]["skip"] == 100
    fake.payment.all.side_effect = RuntimeError("boom")
    with patch("payments.razorpay_client.get_client", return_value=fake):
        assert client.post("/admin/reconciliation/run", headers=ADMIN, json={}).status_code == 400


# =========================================================================== insights
def test_classify_block_reasons():
    assert classify_block("Pending Approval: Cumulative 5500 > Spend Cap (cart-splitting guard)") == "CUMULATIVE_SPEND"
    assert classify_block("Mandate policy: daily cap ₹1000 would be exceeded") == "MANDATE_POLICY"
    assert classify_block("Cart total (25000) exceeds mandate max spend (15000).") == "MANDATE_SCOPE"
    assert classify_block("exceeds remaining mandate budget") == "MANDATE_BUDGET"
    assert classify_block("Intent drift detected") == "INTENT_DRIFT"
    assert classify_block("zzz") == "OTHER"


def test_agent_scorecard_ties_decisions_money_and_disputes_together():
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=100000, max_spend=4000)
    ok, _ = signed_chat(agent_id, signer, {"rzp_pos_mini": 1}, mandate_id=mid)
    big, _ = signed_chat(agent_id, signer, {"rzp_pos_smart": 1}, mandate_id=mid)       # 12500 > 4000 per-cart -> blocked
    assert ok.json()["gating_passed"] and not big.json()["gating_passed"]
    oid = ok.json()["order_id"]
    pid = f"pay_{uid()}"
    webhook("payment.captured", order_id=oid, payment_id=pid, amount_inr=2999)

    def card():
        rep = build_insights("merchant_a", days=1)
        return rep, next(a for a in rep["agents"] if a["agent_id"] == agent_id)

    rep, a = card()
    assert (a["proposals"], a["blocked"], a["paid_orders"], a["gmv_inr"], a["disputes"]) == (2, 1, 1, 2999, 0)
    assert a["block_rate"] == 0.5 and a["risk_tier"] == "GOOD"
    assert rep["value"]["blocked_cart_value_inr"] >= 12500 and rep["block_reasons"].get("MANDATE_SCOPE", 0) >= 1
    assert rep["funnel"]["approved"] >= 1 and 0 < rep["funnel"]["approval_rate"] <= 1

    dispute_event("payment.dispute.created", oid, pid, amount_inr=2999)
    _, a = card()
    assert a["disputes"] == 1 and a["dispute_rate"] == 1.0 and a["risk_tier"] == "WATCH"

    dispute_event("payment.dispute.lost", oid, pid, amount_inr=2999)
    rep, a = card()
    assert a["lost_disputes"] == 1


def test_insights_endpoint_and_alerting():
    r = client.get("/admin/insights", headers=ADMIN, params={"merchant_id": "merchant_a", "days": 7})
    assert r.status_code == 200
    body = r.json()
    assert {"funnel", "value", "disputes", "block_reasons", "agents"} <= set(body)
    assert body["disputes"]["alert_threshold"] == 0.01
    assert client.get("/admin/insights", headers=ADMIN, params={"merchant_id": "nope"}).status_code == 404
    assert client.get("/admin/insights", params={"merchant_id": "merchant_a"}).status_code in (401, 403)


def test_mcp_returns_and_verifies_receipts():
    import mcp_server as m
    agent_id, signer = register_agent()
    mid = issue_mandate(agent_id, budget=10000, max_spend=10000)
    session = uid("mcp")
    args = {"skus": ["rzp_pos_mini"], "quantities": None, "merchant_id": "merchant_a", "agent_id": agent_id,
            "session_id": session, "mandate_id": mid}
    out = json.loads(m.submit_cart_impl(["rzp_pos_mini"], "merchant_a", "sk_test_merchant_a", agent_id,
                                         signer.sign_tool_call("submit_cart", args), session, mid))
    assert out["status"] == "APPROVED" and out["verifiable_receipt"] and out["step_up_required"] is False
    v = json.loads(m.verify_receipt_impl(out["verifiable_receipt"], out["order_id"], 2999))
    assert v["valid"] and v["payload"]["initiator"]["agent_id"] == agent_id


# =========================================================================== timezone regression
@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset is POSIX-only; CI covers Linux")
def test_signed_timestamps_are_unix_time_on_non_utc_hosts(monkeypatch):
    """Regression: naive-UTC datetime.timestamp() is interpreted as *local* time, which skewed webhook
    signature timestamps and receipt `iat` by the host's UTC offset (e.g. 5h30 in India)."""
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        secret = _register_hook(monkeypatch)
        notify.flush_outbox(sender=lambda *a: 200)
        *_, oid, chat = _paid_order()
        seen = []
        notify.flush_outbox(sender=lambda url, headers, body: seen.append((headers, body)) or 204)
        headers, body = next(x for x in seen if json.loads(x[1])["data"].get("order_id") == oid)
        ts = int(dict(kv.split("=") for kv in headers["X-Ambit-Signature"].split(","))["t"])
        assert abs(ts - time.time()) < 5
        assert notify.verify_signature(secret, headers["X-Ambit-Signature"], body)
        iat = receipts.verify_receipt(chat["verifiable_receipt"])["payload"]["iat"]
        assert abs(iat - time.time()) < 60
    finally:
        monkeypatch.undo()
        time.tzset()
