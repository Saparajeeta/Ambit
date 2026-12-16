"""Shared helpers for the end-to-end (identity -> mandate -> order -> webhook -> dispute) tests."""
import hashlib
import hmac
import json
import os
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

from identity.client import AgentSigner
from main import app

client = TestClient(app)
ADMIN = {"X-Admin-Token": "test_admin"}
MERCHANT_KEYS = {"merchant_a": "sk_test_merchant_a", "merchant_b": "sk_test_merchant_b"}


def uid(prefix="t"):
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def register_agent(agent_id=None, label="test"):
    signer = AgentSigner.generate()
    agent_id = agent_id or uid("agent")
    r = client.post("/admin/agents/register", headers=ADMIN,
                    json={"agent_id": agent_id, "public_key_b64": signer.public_key_b64, "label": label})
    assert r.status_code == 200, r.text
    return agent_id, signer


def issue_mandate(agent_id, merchant_id="merchant_a", categories=("hardware",), max_spend=20000, budget=None, hours=24,
                  principal_id=None, policy=None, expect=200):
    body = {"agent_id": agent_id, "merchant_id": merchant_id, "allowed_categories": list(categories),
            "max_spend_inr": max_spend, "expires_in_hours": hours}
    if budget is not None:
        body["budget_inr"] = budget
    if principal_id:
        body["principal_id"] = principal_id
    if policy is not None:
        body["policy"] = policy
    r = client.post("/admin/mandates/issue", headers=ADMIN, json=body)
    assert r.status_code == expect, r.text
    return r.json()["mandate_id"] if expect == 200 else r


def create_principal(name="Asha"):
    r = client.post("/admin/principals", headers=ADMIN, json={"display_name": name, "contact": "+91-90000-00000"})
    assert r.status_code == 200, r.text
    d = r.json()
    return d["principal_id"], {"X-Principal-Token": d["token"]}


def otp_for(principal_id, headers, approval_id):
    feed = client.get(f"/principals/{principal_id}/notifications", headers=headers).json()["notifications"]
    n = next(n for n in feed if n["kind"] == "STEP_UP_REQUIRED" and n["payload"]["approval_id"] == approval_id)
    return n.get("simulated_otp")


def signed_chat(agent_id, signer, skus, *, merchant_id="merchant_a", session_id=None, mandate_id="",
                actor_type="ai_buyer", intent=None, query="buy", nonce=None, timestamp=None, tamper_body=False):
    """POSTs a properly signed /chat with the LLM stubbed to propose `skus` ({sku: qty})."""
    session_id = session_id or uid("sess")
    payload = {"query": query, "session_id": session_id, "merchant_id": merchant_id, "actor_type": actor_type,
               "agent_id": agent_id, "mandate_id": mandate_id}
    raw = json.dumps(payload).encode()
    headers = signer.sign("POST", "/chat", raw, timestamp=timestamp, nonce=nonce)
    if tamper_body:
        payload["query"] = "buy something else entirely"
        raw = json.dumps(payload).encode()
    headers.update({"X-Merchant-Key": MERCHANT_KEYS[merchant_id], "Content-Type": "application/json"})
    first_cat = None
    import json as _j
    cat = {i["id"]: i for i in _j.load(open(os.path.join(os.path.dirname(__file__), "..", "catalog", "catalog.json")))}
    first_cat = cat[next(iter(skus))]["category"]
    llm = {"reasoning": "test", "intent": intent if intent is not None else {"category": first_cat, "max_amount": 10**7},
           "cart_items": [{"sku": s, "quantity": q} for s, q in skus.items()], "reply_to_user": "Added to cart."}
    with patch("main.process_request", return_value=llm):
        return client.post("/chat", content=raw, headers=headers), session_id


def webhook(event, *, order_id=None, payment_id="pay_test1", amount_inr=0, event_id=None, extra_payload=None,
            payment_extra=None):
    payment = {"id": payment_id, "entity": "payment", "order_id": order_id, "amount": amount_inr * 100,
               "status": "captured", "method": "upi"}
    payment.update(payment_extra or {})
    payload = {"entity": "event", "event": event, "payload": {"payment": {"entity": payment}}}
    for k, v in (extra_payload or {}).items():
        payload["payload"][k] = {"entity": v}
    raw = json.dumps(payload).encode()
    sig = hmac.new(os.environ["RAZORPAY_WEBHOOK_SECRET"].encode(), raw, hashlib.sha256).hexdigest()
    headers = {"X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": event_id or uid("evt")}
    return client.post("/webhooks/razorpay", content=raw, headers=headers)


def dispute_event(event, order_id, payment_id, dispute_id="disp_1", amount_inr=100, event_id=None):
    dispute = {"id": dispute_id, "payment_id": payment_id, "amount": amount_inr * 100, "reason_code": "fraudulent",
               "respond_by": 1893456000, "status": event.rsplit(".", 1)[-1], "phase": "chargeback"}
    return webhook(event, order_id=order_id, payment_id=payment_id, event_id=event_id,
                   extra_payload={"dispute": dispute})


def order(order_id):
    r = client.get(f"/admin/orders/{order_id}", headers=ADMIN)
    assert r.status_code == 200, r.text
    return r.json()


def mandate(mandate_id):
    from identity import mandates
    return mandates.get_mandate(mandate_id)
