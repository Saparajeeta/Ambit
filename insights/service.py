# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Merchant risk & growth insights for agent-initiated commerce.

Answers the questions a head of payments actually asks once agents are a sales channel:
  * How much revenue comes through agents, and how much did the gate stop?
  * Which agents are good for business and which are a risk?  (a scorecard, with a recommended action)
  * Why are carts being blocked?  (so rules can be tuned, or the agent fixed)
  * Are we approaching a dispute ratio that would get us in trouble with acquirers/networks?

Everything is computed deterministically from Ambit's own tables: orders (money) and the hash-chained log
(decisions).  No LLM, no estimates presented as facts - "value protected" is the sum of carts the gate
actually refused, labelled as such.
"""
from __future__ import annotations

import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from audit.logger import get_connection

BLOCK_REASON_RULES = [
    ("CUMULATIVE_SPEND", ("cumulative", "cart-splitting")),
    ("INTENT_DRIFT", ("intent_drift", "intent drift")),
    ("MANDATE_BUDGET", ("budget",)),
    ("MANDATE_POLICY", ("mandate policy", "frozen")),
    ("MANDATE_SCOPE", ("mandate", "unallowed category")),
    ("CAPABILITY", ("capability",)),
    ("MALFORMED_INPUT", ("malformed", "invalid", "hallucinated")),
    ("RISK_ENGINE", ("risk", "velocity", "anomal")),
]


def dispute_alert_rate() -> float:
    try:
        return float(os.environ.get("AMBIT_DISPUTE_RATE_ALERT", "0.01"))
    except ValueError:
        return 0.01


def classify_block(reason: str) -> str:
    low = (reason or "").lower()
    for label, needles in BLOCK_REASON_RULES:
        if any(n in low for n in needles):
            return label
    return "OTHER"


def _cart_total(details: Dict[str, Any]) -> int:
    return sum(int(i.get("line_total") or i.get("price_inr") or 0) for i in details.get("cart", []) if isinstance(i, dict))


def build_insights(merchant_id: str, days: int = 30, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    since = (now - timedelta(days=days)).isoformat()
    conn = get_connection()

    # ---- decisions (from the audit chain)
    decisions = Counter()
    blocked_value, pending_value = 0, 0
    reasons = Counter()
    per_agent_decisions: Dict[str, Counter] = defaultdict(Counter)
    rows = conn.execute("SELECT event_type, status, reason, details FROM logs WHERE merchant_id = ? AND timestamp >= ? "
                        "AND event_type IN ('GATING_CHECK','MANDATE_VIOLATION','CAPABILITY_VIOLATION')", (merchant_id, since)).fetchall()
    for r in rows:
        try:
            d = json.loads(r["details"] or "{}")
        except json.JSONDecodeError:
            d = {}
        agent = d.get("agent_id") or ""
        if r["event_type"] == "GATING_CHECK":
            state = r["status"]
            decisions[state] += 1
            if agent:
                per_agent_decisions[agent][state] += 1
            if state == "BLOCKED":
                blocked_value += _cart_total(d)
                reasons[classify_block(r["reason"])] += 1
            elif state == "PENDING_APPROVAL":
                pending_value += _cart_total(d)
        else:
            decisions["BLOCKED"] += 1
            if agent:
                per_agent_decisions[agent]["BLOCKED"] += 1
            blocked_value += _cart_total(d)
            reasons[classify_block(r["reason"])] += 1
    proposals = sum(decisions.values())

    # ---- money (from orders)
    orders = conn.execute("SELECT * FROM orders WHERE merchant_id = ? AND created_at >= ?", (merchant_id, since)).fetchall()
    agent_orders = [o for o in orders if o["agent_id"]]
    paid = [o for o in agent_orders if o["status"] == "PAID"]
    gmv = sum(o["amount_inr"] for o in paid)
    refunded = sum(o["refunded_inr"] for o in agent_orders)
    disputed = [o for o in agent_orders if o["dispute_status"] != "NONE"]
    lost = [o for o in agent_orders if o["dispute_status"] == "LOST"]
    pending_stepups = conn.execute("SELECT COUNT(*) AS n FROM pending_approvals WHERE merchant_id = ? AND status='PENDING' "
                                   "AND approver_type='PRINCIPAL'", (merchant_id,)).fetchone()["n"]
    passports = {r["agent_id"]: r["network_trust_score"] for r in conn.execute("SELECT agent_id, network_trust_score FROM agent_passport").fetchall()}
    key_status: Dict[str, str] = {}
    for r in conn.execute("SELECT agent_id, status FROM agent_keys").fetchall():
        key_status[r["agent_id"]] = r["status"] if key_status.get(r["agent_id"]) in (None, "ACTIVE") else key_status[r["agent_id"]]
    conn.close()

    # ---- per-agent scorecard
    by_agent: Dict[str, List[Any]] = defaultdict(list)
    for o in agent_orders:
        by_agent[o["agent_id"]].append(o)
    alert = dispute_alert_rate()
    scorecard = []
    for agent in sorted(set(by_agent) | set(per_agent_decisions)):
        ao = by_agent.get(agent, [])
        ap = [o for o in ao if o["status"] == "PAID"]
        dec = per_agent_decisions.get(agent, Counter())
        n_dec = sum(dec.values())
        disputes = sum(1 for o in ao if o["dispute_status"] != "NONE")
        lost_n = sum(1 for o in ao if o["dispute_status"] == "LOST")
        dispute_rate = round(disputes / len(ap), 4) if ap else 0.0
        block_rate = round(dec["BLOCKED"] / n_dec, 3) if n_dec else 0.0
        if (lost_n >= 2) or (len(ap) >= 3 and dispute_rate > alert):
            tier, action = "RESTRICT", "Suspend the agent key and review its mandates."
        elif disputes or (n_dec >= 4 and block_rate > 0.5):
            tier, action = "WATCH", "Lower its mandate limits or require buyer step-up until it builds history."
        else:
            tier, action = "GOOD", "No action needed."
        scorecard.append({
            "agent_id": agent, "proposals": n_dec, "blocked": dec["BLOCKED"], "pending": dec["PENDING_APPROVAL"],
            "block_rate": block_rate, "orders": len(ao), "paid_orders": len(ap), "gmv_inr": sum(o["amount_inr"] for o in ap),
            "refunded_inr": sum(o["refunded_inr"] for o in ao), "disputes": disputes, "lost_disputes": lost_n,
            "dispute_rate": dispute_rate, "network_trust_score": passports.get(agent), "key_status": key_status.get(agent, "UNREGISTERED"),
            "risk_tier": tier, "recommended_action": action,
        })
    scorecard.sort(key=lambda r: ({"RESTRICT": 0, "WATCH": 1, "GOOD": 2}[r["risk_tier"]], -r["gmv_inr"]))

    overall_rate = round(len(disputed) / len(paid), 4) if paid else 0.0
    return {
        "merchant_id": merchant_id, "window_days": days, "generated_at": now.isoformat() + "Z",
        "funnel": {"proposals": proposals, "approved": decisions["APPROVED"], "pending_approval": decisions["PENDING_APPROVAL"],
                   "blocked": decisions["BLOCKED"],
                   "approval_rate": round(decisions["APPROVED"] / proposals, 3) if proposals else None,
                   "pending_buyer_stepups_now": pending_stepups},
        "value": {"agent_gmv_inr": gmv, "paid_orders": len(paid), "refunded_inr": refunded,
                  "blocked_cart_value_inr": blocked_value,          # carts the gate actually refused (not a fraud-loss estimate)
                  "awaiting_human_value_inr": pending_value},
        "disputes": {"disputed_orders": len(disputed), "lost": len(lost), "dispute_rate": overall_rate,
                     "alert_threshold": alert, "alert": bool(paid) and len(paid) >= 3 and overall_rate > alert},
        "block_reasons": dict(reasons.most_common()),
        "agents": scorecard,
    }
