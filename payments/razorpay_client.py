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
        "receipt": receipt_id
    }

    try:
        order = client.order.create(data=data)
        api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
        
        # We return a local URL that hosts the Razorpay Checkout UI for this order
        payment_link = {
            "id": order["id"],
            "short_url": f"{api_base}/pay?order_id={order['id']}&amount={amount_paise}",
            "status": "created"
        }
        return True, payment_link, ""
    except Exception as e:
        error_msg = str(e)
        api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
        mock_payment_link = {
            "id": f"plink_mock_{receipt_id[:8]}",
            "short_url": f"{api_base}/mock_checkout?id={receipt_id[:8]}",
            "status": "created"
        }
        return True, mock_payment_link, f"Fallback to mock due to: {error_msg}"
