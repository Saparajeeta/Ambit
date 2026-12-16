"""
Ambit end-to-end demo - no API keys, no network, no server needed.

Runs the whole agentic-payment story in-process against an isolated temp database, with Razorpay in
explicit simulation mode and the LLM stubbed:

  1  A buyer delegates to an AI agent: Ed25519 identity + a budgeted mandate with the BUYER'S OWN rules
  2  A signed purchase -> deterministic gate -> order, plus a verifiable-intent receipt anyone can verify offline
  3  Attacks: replay, tampering, spoofing, over-limit
  4  Step-up: a big cart waits for the buyer's one-time code - the merchant cannot override it
  5  The buyer's panic button (freeze)
  6  Razorpay webhooks arrive duplicated / out of order, one is missed entirely -> reconciliation heals it
  7  Dispute -> sealed evidence pack (buyer consent = the 3-D-Secure of agentic commerce)
  8  An agent that keeps losing disputes is circuit-broken automatically
  9  Merchant insights: agent scorecard

Run:  python demo_agent_lifecycle.py
"""
import base64
import json
import os
import sys
import tempfile
from unittest.mock import patch

_tmp = tempfile.mkdtemp(prefix="ambit_demo_")
os.environ.update({
    "AMBIT_DB_PATH": os.path.join(_tmp, "demo.db"), "ADMIN_TOKEN": "test_admin", "MANDATE_SECRET_KEY": "demo-mandate-secret",
    "RAZORPAY_WEBHOOK_SECRET": "test_webhook", "AMBIT_SIMULATE_PAYMENTS": "true", "AMBIT_AGENT_AUTH": "enforce",
    "AMBIT_SIMULATE_NOTIFICATIONS": "true", "GEMINI_API_KEY": "unused", "AMBIT_ADMIN_RPM": "100000",
})
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tests.helpers import (ADMIN, client, create_principal, dispute_event, issue_mandate, order, otp_for,  # noqa: E402
                           register_agent, signed_chat, uid, webhook)

B, C, G, R, Y, D, X = "\033[1m", "\033[36m", "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"


def step(n, title):
    print(f"\n{B}{C}[{n}] {title}{X}")


def line(label, value, ok=None):
    mark = "" if ok is None else (f"{G}✓{X} " if ok else f"{R}✗{X} ")
    print(f"  {mark}{label:<30}{value}")


def buy(agent_id, signer, mid, sku="rzp_pos_mini", **kw):
    r, _ = signed_chat(agent_id, signer, {sku: 1}, mandate_id=mid, **kw)
    return r


def reason(r):
    d = r.json()
    msg = d.get("gating_reason") or d.get("detail") or d.get("message") or ""
    if isinstance(msg, dict):
        msg = msg.get("message") or msg.get("reason") or json.dumps(msg)
    return str(msg).replace("Agent authentication failed ", "")[:68]


with patch("gating.limits.get_historical_average_amount", return_value=0.0):
    step(1, "Buyer delegates to an agent")
    pid, ph = create_principal("Asha")
    agent_id, signer = register_agent("shopping_agent_01", "demo")
    mid = issue_mandate(agent_id, categories=("hardware",), max_spend=15000, budget=40000, principal_id=pid,
                        policy={"daily_cap_inr": 30000, "step_up_above_inr": 5000})
    line("agent key (Ed25519)", signer.key_id)
    line("mandate", f"{mid}: hardware, <=₹15,000/cart, ₹40,000 budget")
    line("Asha's own rules", "₹30,000/day cap, ask me above ₹5,000")

    step(2, "Signed purchase -> gate -> order + verifiable receipt")
    d = buy(agent_id, signer, mid, query="I need a small POS reader for my shop").json()
    oid = d["order_id"]
    line("gate", f"APPROVED ₹2,999  ({oid})", d["gating_passed"])
    jwks = client.get("/.well-known/jwks.json").json()
    from attestation import receipts
    v = receipts.verify_receipt(d["verifiable_receipt"], expected_order_id=oid, expected_amount_inr=2999, public_jwks=jwks)
    line("receipt verified offline", f"EdDSA, key {v['kid']}", v["valid"])
    p = v["payload"]
    line("  binds", f"agent {p['initiator']['agent_key_id'][:14]}… + mandate + cart {p['order']['cart_sha256'][:10]}…")

    step(3, "Attacks")
    buy(agent_id, signer, mid, nonce="replay-nonce-0001")                       # first use is legitimate...
    line("replayed request", reason(buy(agent_id, signer, mid, nonce="replay-nonce-0001")), False)
    line("tampered body", reason(buy(agent_id, signer, mid, tamper_body=True)), False)
    other_id, other_signer = register_agent("another_agent", "demo")
    line("spoofed identity", reason(signed_chat(agent_id, other_signer, {"rzp_pos_mini": 1}, mandate_id=mid)[0]), False)
    line("over the mandate limit", reason(signed_chat(agent_id, signer, {"rzp_pos_smart": 2}, mandate_id=mid)[0]), False)

    step(4, "Step-up: the buyer, not the merchant, decides")
    big = buy(agent_id, signer, mid, sku="rzp_pos_smart").json()          # ₹12,500 > ₹5,000
    line("agent proposes ₹12,500", f"parked: {big['gating_reason']}", big["step_up_required"])
    line("merchant tries to override", reason(client.post(f"/admin/approve/{big['approval_id']}", headers=ADMIN)), False)
    otp = otp_for(pid, ph, big["approval_id"])
    wrong = client.post(f"/principals/{pid}/approvals/{big['approval_id']}/decide", headers=ph, json={"approve": True, "otp": "000000"})
    line("wrong code", reason(wrong), False)
    ok = client.post(f"/principals/{pid}/approvals/{big['approval_id']}/decide", headers=ph, json={"approve": True, "otp": otp}).json()
    big_oid = ok["order_id"]
    line("Asha approves with her code", f"{big_oid}  liability={order(big_oid)['liability_determination']}", True)

    step(5, "Panic button")
    client.post(f"/principals/{pid}/freeze", headers=ph, json={"reason": "lost my phone"})
    line("agent tries while frozen", reason(buy(agent_id, signer, mid)), False)
    client.post(f"/principals/{pid}/unfreeze", headers=ph)
    line("after unfreeze", "agent can buy again", buy(agent_id, signer, mid).json()["gating_passed"])

    step(6, "Webhooks: duplicates, out-of-order, one missed -> reconciliation")
    pay1 = "pay_demo_001"
    webhook("payment.authorized", order_id=oid, payment_id=pay1, amount_inr=2999, payment_extra={"status": "authorized"})
    webhook("payment.captured", order_id=oid, payment_id=pay1, amount_inr=2999, event_id="evt_cap")
    line("captured (retry)", "ignored: " + webhook("payment.captured", order_id=oid, payment_id=pay1, amount_inr=2999, event_id="evt_cap").json()["status"], True)
    line("authorized (arrives late)", webhook("payment.authorized", order_id=oid, payment_id=pay1, amount_inr=2999,
                                              payment_extra={"status": "authorized"}).json()["effects"][0], True)
    line("order status", order(oid)["status"], order(oid)["status"] == "PAID")
    print(f"  {D}…Razorpay captures the ₹12,500 payment but its webhook never reaches us…{X}")
    missed = {"id": "pay_demo_002", "order_id": big_oid, "amount": 1250000, "status": "captured", "amount_refunded": 0}
    rep = client.post("/admin/reconciliation/run", headers=ADMIN, json={"payments": [missed], "auto_heal": True}).json()
    f = rep["findings"][0]
    line("reconciliation finds", f"{f['type']} ({f['severity']}) -> healed={f['healed']}", f["healed"])
    line("order status", order(big_oid)["status"], order(big_oid)["status"] == "PAID")

    step(7, "Dispute -> evidence pack")
    dispute_event("payment.dispute.created", big_oid, "pay_demo_002", amount_inr=12500)
    pack = client.get(f"/admin/disputes/{big_oid}/evidence-pack", headers=ADMIN).json()
    a = pack["body"]["assessment"]
    line("evidence strength", f"{a['evidence_strength']} -> {a['recommendation']}", a["evidence_strength"] == "STRONG")
    for fct in a["factors"]:
        print(f"      [{G + 'x' + X if fct['passed'] else ' '}] {fct['code']}")
    line("seal intact", client.post("/admin/evidence-pack/verify", headers=ADMIN, json=pack).json()["valid"], True)
    pack["body"]["order"]["amount_inr"] = 1                                    # someone edits the pack
    line("seal after forging the pack", client.post("/admin/evidence-pack/verify", headers=ADMIN, json=pack).json()["valid"], False)

    step(8, "Circuit breaker")
    bad_id, bad_signer = register_agent("sketchy_agent", "demo")
    bad_mid = issue_mandate(bad_id, max_spend=15000, budget=60000)
    orders = [buy(bad_id, bad_signer, bad_mid).json()["order_id"] for _ in range(2)]     # two purchases...
    for i, o in enumerate(orders):                                                         # ...disputed weeks later
        pid_ = f"pay_bad_{i}"
        webhook("payment.captured", order_id=o, payment_id=pid_, amount_inr=2999)
        dispute_event("payment.dispute.lost", o, pid_, dispute_id=f"disp_bad_{i}", amount_inr=2999)
        status = {k["status"] for k in client.get("/admin/agents", headers=ADMIN).json()["keys"] if k["agent_id"] == bad_id}
        line(f"dispute {i + 1} lost", "agent key: " + ", ".join(sorted(status)), None if i == 0 else True)
    line("next purchase", reason(buy(bad_id, bad_signer, bad_mid)), False)

    step(9, "Merchant insights")
    ins = client.get("/admin/insights", headers=ADMIN, params={"merchant_id": "merchant_a", "days": 1}).json()
    print(f"  agent GMV ₹{ins['value']['agent_gmv_inr']:,} | blocked carts ₹{ins['value']['blocked_cart_value_inr']:,} | "
          f"approval rate {ins['funnel']['approval_rate']:.0%}")
    for ag in ins["agents"][:3]:
        tier = {"GOOD": G, "WATCH": Y, "RESTRICT": R}[ag["risk_tier"]] + ag["risk_tier"] + X
        print(f"  {ag['agent_id']:<20}{tier:<20} paid {ag['paid_orders']} | disputes {ag['disputes']} | {ag['recommended_action'][:44]}")

print(f"\n{B}{G}Done.{X} Every step above ran through the same pipeline as the HTTP API, MCP server and approval queue.")
