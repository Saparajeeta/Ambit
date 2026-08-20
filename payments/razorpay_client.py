import os
import razorpay
from typing import Dict, Tuple

# Initialize Razorpay client only if keys are present (for test mode)
def get_client():
    key_id = os.environ.get("RAZORPAY_KEY_ID")
    key_secret = os.environ.get("RAZORPAY_KEY_SECRET")
    if not key_id or not key_secret:
        return None
    return razorpay.Client(auth=(key_id, key_secret))

def create_test_order(amount_inr: int, receipt_id: str) -> Tuple[bool, Dict, str]:
    """
    Creates a test mode order via Razorpay API.
    Returns (success_boolean, order_dict_or_none, error_message_or_empty)
    amount_inr: the amount in INR (it will be converted to paise internally)
    """
    client = get_client()
    if not client:
        return False, {}, "Razorpay keys not configured in environment."

    amount_paise = amount_inr * 100
    data = {
        "amount": amount_paise,
        "currency": "INR",
        "receipt": receipt_id,
        "payment_capture": 1 # auto capture
    }

    try:
        order = client.order.create(data=data)
        return True, order, ""
    except Exception as e:
        # Graceful failure without crashing
        return False, {}, f"Razorpay API Error: {str(e)}"
