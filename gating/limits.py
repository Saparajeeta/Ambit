from typing import List, Dict, Tuple

SPEND_CAP_INR = 50000
MAX_HARDWARE_ITEMS = 2

def check_cart_limits(cart_items: List[Dict]) -> Tuple[bool, str]:
    """
    Checks a cart against hard-coded business limits.
    Returns (True, "Approved") if passes, or (False, "Reason...") if blocked.
    The input cart_items should be a list of item dictionaries (matching catalog.json).
    """
    if not cart_items:
        return False, "Cart is empty."

    total_spend = sum(item.get("price_inr", 0) for item in cart_items)
    
    if total_spend > SPEND_CAP_INR:
        return False, f"Cart total ₹{total_spend} exceeds the maximum allowed B2B spend cap of ₹{SPEND_CAP_INR}."
    
    hardware_count = sum(1 for item in cart_items if item.get("category") == "hardware")
    if hardware_count > MAX_HARDWARE_ITEMS:
        return False, f"Cart contains {hardware_count} hardware items, which exceeds the limit of {MAX_HARDWARE_ITEMS} per transaction."

    return True, "Cart approved. Within spend and category limits."
