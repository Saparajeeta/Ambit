# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""
Control-plane API: agent identity registry & kill switch, mandate revocation/budgets,
order lifecycle, refunds and dispute evidence packs.
"""
from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from audit.logger import log_event
from core.security import check_admin_rate_limit, verify_admin
from disputes import evidence
from identity import agents, mandates
from payments import lifecycle

router = APIRouter()


def _admin(request: Request, token: Optional[str]) -> None:
    check_admin_rate_limit(request.client.host if request.client else None)
    verify_admin(token)


class RegisterAgentRequest(BaseModel):
    agent_id: str
    public_key_b64: str
    label: str = ""


class StatusRequest(BaseModel):
    status: str            # ACTIVE | SUSPENDED | REVOKED
    reason: str = ""


class RevokeMandateRequest(BaseModel):
    reason: str = ""


class RefundRequest(BaseModel):
    amount_inr: Optional[int] = None
    reason: str = ""


class VerifyPaymentRequest(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


@router.get("/health")
async def health():
    return {"status": "ok", "agent_auth": agents.agent_auth_mode()}


# ---------------------------------------------------------------- agent identity
@router.post("/admin/agents/register")
async def register_agent(req: RegisterAgentRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    try:
        out = agents.register_agent_key(req.agent_id, req.public_key_b64, req.label)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    log_event("SYSTEM", "SYSTEM", "admin", "AGENT_KEY_REGISTERED", out, f"Public key registered for {req.agent_id}", "SUCCESS")
    return out


@router.get("/admin/agents")
async def list_agents(request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    return {"keys": agents.list_agent_keys()}


@router.post("/admin/agents/{agent_id}/status")
async def set_agent_status(agent_id: str, req: StatusRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    """Kill switch: SUSPENDED / REVOKED blocks every key of the agent immediately."""
    _admin(request, x_admin_token)
    try:
        n = agents.set_agent_status(agent_id, req.status, req.reason)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if n == 0:
        raise HTTPException(status_code=404, detail="No keys registered for this agent")
    log_event("SYSTEM", "SYSTEM", "admin", "AGENT_STATUS_CHANGED", {"agent_id": agent_id, "status": req.status},
              req.reason or f"Agent set to {req.status}", "SUCCESS")
    return {"agent_id": agent_id, "status": req.status, "keys_updated": n}


# ---------------------------------------------------------------- mandates
@router.get("/admin/mandates")
async def list_mandates(request: Request, x_admin_token: Optional[str] = Header(None),
                        merchant_id: Optional[str] = None, agent_id: Optional[str] = None):
    _admin(request, x_admin_token)
    return {"mandates": mandates.list_mandates(merchant_id, agent_id)}


@router.post("/admin/mandates/{mandate_id}/revoke")
async def revoke_mandate(mandate_id: str, req: RevokeMandateRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    """Instant consent revocation (the merchant-side mirror of revoking a UPI Reserve Pay block)."""
    _admin(request, x_admin_token)
    m = mandates.get_mandate(mandate_id)
    if not m:
        raise HTTPException(status_code=404, detail="Unknown mandate")
    changed = mandates.revoke_mandate(mandate_id, req.reason)
    if changed:
        log_event("SYSTEM", m["merchant_id"], "admin", "MANDATE_REVOKED", {"mandate_id": mandate_id, "agent_id": m["agent_id"]},
                  req.reason or "Mandate revoked", "SUCCESS")
    return {"mandate_id": mandate_id, "revoked": True, "already_revoked": not changed}


# ---------------------------------------------------------------- payments / orders
@router.post("/payments/verify")
async def verify_payment(req: VerifyPaymentRequest):
    """Verifies the Razorpay Standard Checkout signature returned to the browser."""
    return lifecycle.confirm_checkout_callback(req.razorpay_order_id, req.razorpay_payment_id, req.razorpay_signature)


@router.get("/admin/orders")
async def list_orders(request: Request, x_admin_token: Optional[str] = Header(None), merchant_id: Optional[str] = None):
    _admin(request, x_admin_token)
    return {"orders": lifecycle.list_orders(merchant_id)}


@router.get("/admin/orders/{order_id}")
async def get_order(order_id: str, request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    order = lifecycle.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Unknown order")
    return order


@router.post("/admin/orders/{order_id}/refund")
async def refund(order_id: str, req: RefundRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    out = lifecycle.refund_order(order_id, req.amount_inr, req.reason)
    if not out["ok"]:
        raise HTTPException(status_code=422, detail=out["error"])
    return out


@router.post("/admin/orders/expire-stale")
async def expire_stale(request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    return {"expired": lifecycle.expire_stale_orders()}


@router.get("/admin/webhook-events")
async def webhook_events(request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    return {"events": lifecycle.list_webhook_events()}


# ---------------------------------------------------------------- disputes
@router.get("/admin/disputes/{ref}/evidence-pack")
async def evidence_pack(ref: str, request: Request, x_admin_token: Optional[str] = Header(None), format: str = "json"):
    """`ref` is a Razorpay order id or payment id."""
    _admin(request, x_admin_token)
    try:
        pack = evidence.build_evidence_pack(ref)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if format == "markdown":
        return PlainTextResponse(evidence.render_explanation_letter(pack), media_type="text/markdown")
    return pack


@router.post("/admin/evidence-pack/verify")
async def verify_evidence_pack(pack: Dict[str, Any], request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    return evidence.verify_pack(pack)
