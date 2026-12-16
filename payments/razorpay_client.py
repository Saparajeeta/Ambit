import hashlib
import hmac
import os
from typing import Any, Dict, Optional, Tuple

import razorpay


def _truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def simulation_enabled() -> bool:
    """
    Offline/demo mode. Payments are NEVER silently simulated: unless
    AMBIT_SIMULATE_PAYMENTS=true, any Razorpay failure is surfaced as a failure
    (the previous behaviour returned a fake *successful* payment link on any API
    error - dangerous in anything that resembles production).
    """
    return _truthy("AMBIT_SIMULATE_PAYMENTS")


def api_base() -> str:
    return os.environ.get("API_BASE_URL", "http://localhost:8000")


# Initialize Razorpay client only if keys are present (for test mode)
def get_client():
    key_id = os.environ.get("RAZORPAY_KEY_ID")
    key_secret = os.environ.get("RAZORPAY_KEY_SECRET")
    if not key_id or not key_secret:
        return None
    return razorpay.Client(auth=(key_id, key_secret))


def _simulated_order(receipt_id: str, amount_paise: int, reason: str = "") -> Dict[str, Any]:
    oid = f"order_sim_{receipt_id[:14]}"
    return {
        "id": oid,
        "short_url": f"{api_base()}/mock_checkout?id={oid}",
        "status": "created",
        "simulated": True,
        "amount_paise": amount_paise,
        "note": reason,
    }


def create_order(amount_inr: int, receipt_id: str, notes: Optional[Dict[str, str]] = None) -> Tuple[bool, Dict[str, Any], str]:
    """
    Creates a Razorpay Order (the object Standard Checkout and webhooks are keyed on).
    Returns (success, order_dict, error_message). amount_inr is whole rupees.
    `notes` (max 15 pairs / 256 chars each per Razorpay) carry Ambit's agent/mandate ids so a
    payment can always be traced back to the authorisation that allowed it.
    """
    if not isinstance(amount_inr, int) or amount_inr <= 0:
        return False, {}, f"Invalid amount: {amount_inr!r}"
    amount_paise = amount_inr * 100
    safe_notes = {str(k)[:40]: str(v)[:256] for k, v in (notes or {}).items()}

    client = get_client()
    if not client:
        if simulation_enabled():
            return True, _simulated_order(receipt_id, amount_paise, "no keys configured"), ""
        return False, {}, "Razorpay keys not configured in environment."

    try:
        order = client.order.create(data={
            "amount": amount_paise,
            "currency": "INR",
            "receipt": receipt_id[:40],
            "notes": safe_notes,
        })
        return True, {
            "id": order["id"],
            # Hosted checkout page that opens Razorpay Standard Checkout for this order.
            "short_url": f"{api_base()}/pay?order_id={order['id']}",
            "status": "created",
            "simulated": False,
            "amount_paise": amount_paise,
        }, ""
    except Exception as e:  # network error, bad keys, 4xx from Razorpay ...
        err = str(e)
        if simulation_enabled():
            return True, _simulated_order(receipt_id, amount_paise, err), ""
        return False, {}, f"Razorpay order creation failed: {err}"


def create_payment_link(amount_inr: int, receipt_id: str, description: str = "") -> Tuple[bool, Dict, str]:
    """Backwards-compatible alias for create_order()."""
    return create_order(amount_inr, receipt_id, {"description": description} if description else None)


def verify_payment_signature(order_id: str, payment_id: str, signature: str, key_secret: Optional[str] = None) -> bool:
    """
    Standard Checkout signature check (Razorpay docs): the `razorpay_signature` returned to the
    browser is HMAC-SHA256(order_id + "|" + razorpay_payment_id) keyed with the API *key secret*.
    The browser callback proves nothing until this passes - and even then the webhook is the
    source of truth for state.
    """
    secret = key_secret if key_secret is not None else os.environ.get("RAZORPAY_KEY_SECRET", "")
    if not (secret and order_id and payment_id and signature):
        return False
    expected = hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def create_refund(payment_id: str, amount_inr: int, notes: Optional[Dict[str, str]] = None) -> Tuple[bool, Dict[str, Any], str]:
    """Refunds (part of) a captured payment. Simulated only when AMBIT_SIMULATE_PAYMENTS is on."""
    if amount_inr <= 0:
        return False, {}, "Refund amount must be positive"
    client = get_client()
    if client and not payment_id.startswith("pay_sim_"):
        try:
            refund = client.payment.refund(payment_id, {"amount": amount_inr * 100, "notes": notes or {}})
            return True, {"id": refund["id"], "amount_paise": refund.get("amount"), "simulated": False}, ""
        except Exception as e:
            if not simulation_enabled():
                return False, {}, f"Razorpay refund failed: {e}"
    elif not simulation_enabled():
        return False, {}, "Razorpay keys not configured in environment."
    return True, {"id": f"rfnd_sim_{payment_id[-10:]}", "amount_paise": amount_inr * 100, "simulated": True}, ""


def fetch_payments(from_ts: int, to_ts: int, page_size: int = 100, max_pages: int = 50) -> Tuple[bool, list, str]:
    """
    Pulls payments from Razorpay for a time window (GET /payments?from&to&count&skip), for reconciliation.
    Returns (ok, payments, error).  In simulation mode there is no remote ledger, so this refuses rather
    than pretending that "no payments" means "all clear".
    """
    client = get_client()
    if not client:
        return False, [], ("No Razorpay client (simulation mode or missing keys): upload a payments export "
                           "instead of fetching.")
    payments: list = []
    try:
        for page in range(max_pages):
            batch = client.payment.all({"from": from_ts, "to": to_ts, "count": page_size, "skip": page * page_size})
            items = batch.get("items", [])
            payments.extend(items)
            if len(items) < page_size:
                break
    except Exception as e:
        return False, payments, f"Razorpay fetch failed: {e}"
    return True, payments, ""
