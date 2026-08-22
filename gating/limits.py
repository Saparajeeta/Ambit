# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

from typing import List, Dict, Tuple
from audit.logger import get_merchant_config, get_transaction_velocity, get_historical_average_amount
from trust.ledger import get_effective_trust_score

def check_cart_limits(cart_items: List[Dict], merchant_id: str = "merchant_a", session_id: str = "", agent_id: str = "") -> Tuple[str, str]:
    """
    Checks a cart against dynamic business limits from the database for the given merchant.
    Returns (status, "Reason...") where status is 'APPROVED', 'PENDING_APPROVAL', or 'BLOCKED'.
    """
    # [SECURITY BOUNDARY]: The AI agent NEVER writes to merchant_config. 
    # This gating layer ONLY READS limits from the DB.
    
    if not cart_items:
        return "BLOCKED", "Cart is empty."
        
    config = get_merchant_config(merchant_id)
    if not config:
        return "BLOCKED", f"Configuration not found for merchant {merchant_id}. Failsafe: Blocked."
        
    spend_cap_floor = config.get("spend_cap_floor_inr", 0)
    spend_cap_ceiling = config.get("spend_cap_ceiling_inr", 0)
    escalation_floor = config.get("escalation_floor_inr", 0)
    escalation_ceiling = config.get("escalation_ceiling_inr", 0)
    max_hardware_items = config.get("max_hardware_items", 0)

    # Calculate effective caps based on trust score
    trust_score = get_effective_trust_score(agent_id, merchant_id) if agent_id else 50.0
    scale_factor = trust_score / 100.0
    
    spend_cap_inr = int(spend_cap_floor + (spend_cap_ceiling - spend_cap_floor) * scale_factor)
    escalation_cap_inr = int(escalation_floor + (escalation_ceiling - escalation_floor) * scale_factor)

    # 1. Fraud Signal: Velocity Check
    velocity = get_transaction_velocity(session_id)
    if velocity > 3:
        return "BLOCKED", f"High transaction velocity detected ({velocity} attempts in 60s). Failsafe: Blocked."

    # 1.5 Defensive Check: Max Items
    if len(cart_items) > 50:
        return "BLOCKED", f"Cart contains {len(cart_items)} items, exceeding the defensive limit of 50."

    # 2. Basic Category Limits
    hardware_count = sum(1 for item in cart_items if item.get("category") == "hardware")
    if hardware_count > max_hardware_items:
        return "BLOCKED", f"Cart contains {hardware_count} hardware items, which exceeds the limit of {max_hardware_items} per transaction."

    # 3. Spend Caps & Escalation (3-State Workflow)
    total_spend = sum(item.get("price_inr", 0) for item in cart_items)
    
    # Fraud Signal: Amount Anomaly
    hist_avg = get_historical_average_amount(merchant_id)
    anomaly_flag = ""
    if hist_avg > 0 and total_spend > (hist_avg * 5):
        anomaly_flag = f" [WARNING: Amount is >5x historical average of ₹{hist_avg:.2f}]"
    
    if total_spend > escalation_cap_inr:
        return "BLOCKED", f"Cart total ₹{total_spend} exceeds the maximum escalation cap of ₹{escalation_cap_inr}."
    elif total_spend > spend_cap_inr:
        return "PENDING_APPROVAL", f"Cart total ₹{total_spend} exceeds auto-approve cap of ₹{spend_cap_inr} but is within escalation limits. Routing for manager sign-off.{anomaly_flag}"

    return "APPROVED", f"Cart approved. Within auto-approve spend and category limits.{anomaly_flag}"
