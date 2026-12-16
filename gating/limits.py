# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

from typing import List, Dict, Tuple, Any
import os
from audit.logger import get_merchant_config, get_transaction_velocity, get_historical_average_amount, get_recent_committed_spend
from trust.ledger import get_effective_trust_score

def cumulative_window_minutes() -> int:
    try:
        return int(os.environ.get("AMBIT_CUMULATIVE_WINDOW_MIN", "60"))
    except ValueError:
        return 60


def check_intent_drift(intent: Dict[str, Any], cart_items: List[Dict], total_spend: int, mode: str = "baseline") -> Tuple[bool, str, str]:
    """
    Checks if the proposed cart drifts significantly from the inferred user intent.
    Returns (has_drift, drift_reason, risk_level)
    """
    if not intent:
        return False, "", "LOW"
        
    category = intent.get("category", "").lower()
    max_amount = intent.get("max_amount")
    max_amount = float(max_amount) if max_amount is not None else 0.0
    
    # Check category drift
    if category and category != "none" and category != "general":
        if mode == "upsell":
            # In upsell mode, just verify the primary item exists in the cart
            has_primary = any(item.get("category", "").lower() == category for item in cart_items)
            if not has_primary:
                return True, f"Intent category was '{category}', but primary item missing from cart.", "MEDIUM"
            
            # Amount drift: only check the primary items against the budget
            primary_total = sum(item.get("line_total", 0) for item in cart_items if item.get("category", "").lower() == category)
            if max_amount > 0 and primary_total > (max_amount * 1.10):
                return True, f"Primary item total ₹{primary_total} exceeds stated intent max amount of ₹{max_amount} by >10%.", "MEDIUM"
            return False, "", "LOW"
        else:
            for item in cart_items:
                item_cat = item.get("category", "").lower()
                if item_cat and item_cat != category:
                    return True, f"Intent category was '{category}', but cart contains '{item_cat}'.", "MEDIUM"
                
    # Check amount drift (10% tolerance) for baseline/non-upsell
    if max_amount > 0 and total_spend > (max_amount * 1.10):
        return True, f"Cart total ₹{total_spend} exceeds stated intent max amount of ₹{max_amount} by >10%.", "MEDIUM"
        
    return False, "", "LOW"

def check_cart_limits(cart_items: List[Dict], merchant_id: str = "merchant_a", session_id: str = "", agent_id: str = "", intent: Dict[str, Any] = None, mode: str = "baseline") -> Tuple[str, str, List[str]]:
    """
    Checks a cart against dynamic business limits from the database for the given merchant.
    Returns (status, "Reason...", decision_trace_list)
    where status is 'APPROVED', 'PENDING_APPROVAL', or 'BLOCKED'.
    """
    trace = []
    
    if not cart_items:
        trace.append("[FAIL] Empty Cart")
        return "BLOCKED", "Cart is empty.", trace
        
    config = get_merchant_config(merchant_id)
    if not config:
        trace.append("[FAIL] Missing merchant configuration")
        return "BLOCKED", f"Configuration not found for merchant {merchant_id}. Failsafe: Blocked.", trace
        
    spend_cap_floor = config.get("spend_cap_floor_inr", 0)
    spend_cap_ceiling = config.get("spend_cap_ceiling_inr", 0)
    escalation_floor = config.get("escalation_floor_inr", 0)
    escalation_ceiling = config.get("escalation_ceiling_inr", 0)
    max_hardware_items = config.get("max_hardware_items", 0)

    # Trust Score Check
    score_result = get_effective_trust_score(agent_id, merchant_id) if agent_id else (50.0, ["[PASS] No agent identity - using default trust (50)"])
    if isinstance(score_result, tuple):
        trust_score, trust_trace = score_result
        trace.extend(trust_trace)
    else:
        trust_score = score_result
        
    scale_factor = trust_score / 100.0
    
    spend_cap_inr = int(spend_cap_floor + (spend_cap_ceiling - spend_cap_floor) * scale_factor)
    escalation_cap_inr = int(escalation_floor + (escalation_ceiling - escalation_floor) * scale_factor)

    trace.append(f"[INFO] Applied Spend Cap: ₹{spend_cap_inr}, Escalation Cap: ₹{escalation_cap_inr}")

    # Initialize Risk Level
    risk_level = "LOW"
    risk_reasons = []

    # 1. Fraud Signal: Velocity Check
    velocity = get_transaction_velocity(session_id)
    if velocity > 3:
        risk_level = "CRITICAL"
        risk_reasons.append(f"VELOCITY_ANOMALY: {velocity} attempts in 60s")

    # 1.5 Defensive Check: Max Items
    if len(cart_items) > 50:
        risk_level = "HIGH"
        risk_reasons.append(f"DEFENSIVE_LIMIT: {len(cart_items)} items > 50")

    # 2. Basic Category Limits
    hardware_count = sum(item.get("quantity", 1) for item in cart_items if item.get("category") == "hardware")
    if hardware_count > max_hardware_items:
        risk_level = "HIGH"
        risk_reasons.append(f"POLICY_VIOLATION: {hardware_count} hardware items exceeds {max_hardware_items}")

    # 3. Spend Caps & Anomaly
    total_spend = sum(item.get("line_total", 0) for item in cart_items)

    # 2.5 Malformed amounts. A negative line item could otherwise net a cart under every cap.
    if any(item.get("line_total", 0) < 0 for item in cart_items):
        risk_level = "HIGH"
        risk_reasons.append("MALFORMED_AMOUNT: negative line total in cart")

    # 2.6 Cart-splitting guard: caps apply to the CUMULATIVE committed spend of this session
    #     *or* this agent identity inside a rolling window - not just to this one request.
    #     Keyed on agent_id as well as session_id so rotating session ids does not reset it.
    window = cumulative_window_minutes()
    recent_spend = get_recent_committed_spend(session_id, agent_id, window)
    cumulative_spend = recent_spend + total_spend
    if recent_spend > 0:
        trace.append(f"[INFO] Cumulative spend in last {window}m: ₹{recent_spend} already committed + ₹{total_spend} this cart = ₹{cumulative_spend}")
    
    hist_avg = get_historical_average_amount(merchant_id)
    if hist_avg > 0 and total_spend > (hist_avg * 5):
        if risk_level in ["LOW", "MEDIUM"]:
            risk_level = "MEDIUM"
        risk_reasons.append(f"AMOUNT_OUTLIER: >5x historical avg of ₹{hist_avg:.2f}")
        
    # 4. Intent Drift
    if intent:
        has_drift, drift_reason, drift_risk = check_intent_drift(intent, cart_items, total_spend, mode)
        if has_drift:
            if risk_level == "LOW":
                risk_level = drift_risk
            risk_reasons.append(f"INTENT_DRIFT: {drift_reason}")
            
    # Trust level penalty
    if trust_score < 30.0:
        if risk_level == "LOW":
            risk_level = "MEDIUM"
        risk_reasons.append(f"LOW_TRUST_AGENT: score {trust_score:.1f}")

    trace.append(f"[RISK] Assessed Level: {risk_level}")
    for reason in risk_reasons:
        trace.append(f"[RISK REASON] {reason}")

    # Map Risk Level to Action
    if risk_level == "CRITICAL":
        trace.append("[FAIL] Blocked due to CRITICAL risk.")
        return "BLOCKED", f"Security Event: {', '.join(risk_reasons)}", trace
    elif risk_level == "HIGH":
        trace.append("[FAIL] Blocked due to HIGH risk.")
        return "BLOCKED", f"Policy Violation: {', '.join(risk_reasons)}", trace

    # Check limits
    if total_spend > escalation_cap_inr:
        trace.append(f"[FAIL] Blocked: Total ₹{total_spend} > Escalation Cap ₹{escalation_cap_inr}")
        return "BLOCKED", f"Cart total ₹{total_spend} exceeds the maximum escalation cap of ₹{escalation_cap_inr}.", trace
    elif cumulative_spend > escalation_cap_inr:
        trace.append(f"[FAIL] Blocked: Cumulative ₹{cumulative_spend} > Escalation Cap ₹{escalation_cap_inr} (cart-splitting guard)")
        return "BLOCKED", (f"CUMULATIVE_SPEND: ₹{recent_spend} already committed in the last {window} minutes plus this cart "
                           f"(₹{total_spend}) = ₹{cumulative_spend}, which exceeds the escalation cap of ₹{escalation_cap_inr}."), trace
    elif cumulative_spend > spend_cap_inr:
        if total_spend > spend_cap_inr:
            trace.append(f"[WARN] Pending Approval: Total ₹{total_spend} > Spend Cap ₹{spend_cap_inr}")
            reason = f"Cart total ₹{total_spend} exceeds auto-approve cap of ₹{spend_cap_inr}."
        else:
            trace.append(f"[WARN] Pending Approval: Cumulative ₹{cumulative_spend} > Spend Cap ₹{spend_cap_inr} (cart-splitting guard)")
            reason = (f"CUMULATIVE_SPEND: ₹{recent_spend} already committed in the last {window} minutes plus this cart "
                      f"(₹{total_spend}) = ₹{cumulative_spend} exceeds auto-approve cap of ₹{spend_cap_inr}.")
        if risk_reasons:
            reason += f" Additional flags: {', '.join(risk_reasons)}"
        return "PENDING_APPROVAL", reason, trace
        
    if risk_level == "MEDIUM":
        trace.append(f"[WARN] Pending Approval forced due to MEDIUM risk.")
        return "PENDING_APPROVAL", f"Manager review required due to risk factors: {', '.join(risk_reasons)}", trace

    trace.append("[PASS] Cart approved. Within auto-approve limits and low risk.")
    return "APPROVED", "Cart approved. Within auto-approve spend and category limits.", trace
