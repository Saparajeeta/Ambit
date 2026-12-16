# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""Network-facing surface: verifiable receipts, merchant webhooks/outbox, reconciliation, insights."""
import hashlib
import hmac
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from attestation import receipts
from audit.logger import get_merchant_config
from core.security import check_admin_rate_limit, verify_admin
from insights.service import build_insights
from notifications import service as notify
from payments import lifecycle, razorpay_client, reconcile
from routes.control_plane import _admin

router = APIRouter()


class VerifyReceiptRequest(BaseModel):
    receipt: str
    expected_order_id: Optional[str] = None
    expected_amount_inr: Optional[int] = None


class WebhookRequest(BaseModel):
    merchant_id: str
    url: str


class ReconcileRequest(BaseModel):
    payments: Optional[List[Dict[str, Any]]] = None     # a Razorpay payments export; omit to fetch live
    from_ts: Optional[int] = None
    to_ts: Optional[int] = None
    auto_heal: bool = False
    merchant_id: Optional[str] = None
    export_is_complete_since: Optional[str] = None


# ---------------------------------------------------------------- verifiable intent receipts
@router.get("/.well-known/jwks.json")
async def well_known_jwks():
    """Ambit's public receipt-verification key (JWK Set). Safe to cache; issuers verify offline with it."""
    return receipts.jwks()


@router.get("/orders/{order_id}/receipt")
async def order_receipt(order_id: str, request: Request, x_merchant_key: Optional[str] = Header(None),
                        x_admin_token: Optional[str] = Header(None)):
    order = lifecycle.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Unknown order")
    if x_admin_token:
        check_admin_rate_limit(request.client.host)
        verify_admin(x_admin_token)
    else:                                             # a merchant may only read its own orders
        cfg = get_merchant_config(order["merchant_id"])
        ok = bool(x_merchant_key and cfg and hmac.compare_digest(cfg.get("api_key_hash", ""), hashlib.sha256(x_merchant_key.encode()).hexdigest()))
        if not ok:
            raise HTTPException(status_code=401, detail="Unauthorized")
    jws = receipts.issue_for_order(order_id)
    return {"order_id": order_id, "receipt": jws, "verification": receipts.verify_receipt(jws, expected_order_id=order_id,
                                                                                         expected_amount_inr=order["amount_inr"])}


@router.post("/receipts/verify")
async def verify_receipt(req: VerifyReceiptRequest):
    """Public: needs no credentials, reveals nothing that the receipt does not already contain."""
    return receipts.verify_receipt(req.receipt, expected_order_id=req.expected_order_id,
                                   expected_amount_inr=req.expected_amount_inr)


# ---------------------------------------------------------------- merchant webhooks / outbox
@router.post("/admin/webhooks")
async def register_webhook(req: WebhookRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    if not get_merchant_config(req.merchant_id):
        raise HTTPException(status_code=404, detail="Unknown merchant")
    try:
        return notify.register_webhook(req.merchant_id, req.url)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.post("/admin/outbox/flush")
async def flush_outbox(request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    return notify.flush_outbox()


@router.get("/admin/notifications")
async def merchant_notifications(merchant_id: str, request: Request, x_admin_token: Optional[str] = Header(None), limit: int = 50):
    _admin(request, x_admin_token)
    return {"notifications": notify.list_feed("merchant", merchant_id, min(limit, 200))}


# ---------------------------------------------------------------- reconciliation & insights
@router.post("/admin/reconciliation/run")
async def run_reconciliation(req: ReconcileRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    payments = req.payments
    if payments is None:
        import time
        to_ts = req.to_ts or int(time.time())
        ok, payments, err = razorpay_client.fetch_payments(req.from_ts or to_ts - 86400, to_ts)
        if not ok:
            raise HTTPException(status_code=400, detail=err)
    return reconcile.reconcile(payments, auto_heal=req.auto_heal, merchant_id=req.merchant_id,
                               export_is_complete_since=req.export_is_complete_since)


@router.get("/admin/insights")
async def insights(merchant_id: str, request: Request, x_admin_token: Optional[str] = Header(None), days: int = 30):
    _admin(request, x_admin_token)
    if not get_merchant_config(merchant_id):
        raise HTTPException(status_code=404, detail="Unknown merchant")
    return build_insights(merchant_id, max(1, min(days, 365)))
