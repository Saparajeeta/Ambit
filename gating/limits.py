# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

from typing import List, Dict, Tuple
from audit.logger import get_merchant_config, get_transaction_velocity, get_historical_average_amount

def check_cart_limits(cart_items: List[Dict], merchant_id: str = "merchant_a", session_id: str = "") -> Tuple[str, str]:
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
        
    spend_cap_inr = config.get("spend_cap_inr", 0)
    escalation_cap_inr = config.get("escalation_cap_inr", 0)
    max_hardware_items = config.get("max_hardware_items", 0)

    # 1. Fraud Signal: Velocity Check
    velocity = get_transaction_velocity(session_id)
    if velocity > 3:
        return "BLOCKED", f"High transaction velocity detected ({velocity} attempts in 60s). Failsafe: Blocked."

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
