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

def create_payment_link(amount_inr: int, receipt_id: str, description: str) -> Tuple[bool, Dict, str]:
    """
    Creates a test mode Payment Link via Razorpay API.
    Returns (success_boolean, link_dict_or_none, error_message_or_empty)
    amount_inr: the amount in INR (it will be converted to paise internally)
    """
    client = get_client()
    if not client:
        return False, {}, "Razorpay keys not configured in environment."

    amount_paise = amount_inr * 100
    data = {
        "amount": amount_paise,
        "currency": "INR",
        "accept_partial": False,
        "description": description,
        "customer": {
            "name": "Test Merchant Buyer",
            "email": "buyer@testmerchant.com",
            "contact": "+919876543210"
        },
        "notify": {
            "sms": False,
            "email": False
        },
        "reminder_enable": False,
        "reference_id": receipt_id
    }

    try:
        payment_link = client.payment_link.create(data)
        return True, payment_link, ""
    except Exception as e:
        # Graceful failure without crashing
        return False, {}, f"Razorpay API Error: {str(e)}"
