from typing import List, Dict, Tuple
from audit.logger import get_merchant_config

def check_cart_limits(cart_items: List[Dict]) -> Tuple[bool, str]:
    """
    Checks a cart against dynamic business limits from the database.
    Returns (True, "Approved") if passes, or (False, "Reason...") if blocked.
    The input cart_items should be a list of item dictionaries (matching catalog.json).
    """
    if not cart_items:
        return False, "Cart is empty."
        
    config = get_merchant_config()
    spend_cap_inr = config.get("spend_cap_inr", 50000)
    max_hardware_items = config.get("max_hardware_items", 2)

    total_spend = sum(item.get("price_inr", 0) for item in cart_items)
    
    if total_spend > spend_cap_inr:
        return False, f"Cart total ₹{total_spend} exceeds the maximum allowed B2B spend cap of ₹{spend_cap_inr}."
    
    hardware_count = sum(1 for item in cart_items if item.get("category") == "hardware")
    if hardware_count > max_hardware_items:
        return False, f"Cart contains {hardware_count} hardware items, which exceeds the limit of {max_hardware_items} per transaction."

    return True, "Cart approved. Within dynamic spend and category limits."
