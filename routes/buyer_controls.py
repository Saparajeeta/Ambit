# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""Buyer (principal) API: the person's own controls over the agents acting for them."""
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from audit.logger import get_connection
from core.security import check_admin_rate_limit
from notifications import service as notify
from principals import service as principals
from principals.service import PrincipalError
from routes.control_plane import _admin

router = APIRouter()


class CreatePrincipalRequest(BaseModel):
    display_name: str
    contact: str = ""


class ReasonRequest(BaseModel):
    reason: str = ""


class DecideRequest(BaseModel):
    approve: bool
    otp: str = ""


def _auth(request: Request, principal_id: str, token: Optional[str]) -> None:
    check_admin_rate_limit(request.client.host)      # same per-IP limiter: stops token brute force
    try:
        principals.authenticate(principal_id, token)
    except PrincipalError as e:
        raise HTTPException(status_code=e.status, detail=e.message)


# ---------------------------------------------------------------- operator side
@router.post("/admin/principals")
async def create_principal(req: CreatePrincipalRequest, request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    return principals.create_principal(req.display_name, req.contact)


@router.get("/admin/principals")
async def list_principals(request: Request, x_admin_token: Optional[str] = Header(None)):
    _admin(request, x_admin_token)
    return {"principals": principals.list_principals()}


# ---------------------------------------------------------------- buyer side
@router.get("/principals/{principal_id}/me")
async def me(principal_id: str, request: Request, x_principal_token: Optional[str] = Header(None)):
    _auth(request, principal_id, x_principal_token)
    return principals.get_principal(principal_id)


@router.get("/principals/{principal_id}/mandates")
async def my_mandates(principal_id: str, request: Request, x_principal_token: Optional[str] = Header(None)):
    _auth(request, principal_id, x_principal_token)
    return {"mandates": principals.list_mandates_for(principal_id)}


@router.post("/principals/{principal_id}/mandates/{mandate_id}/revoke")
async def revoke_my_mandate(principal_id: str, mandate_id: str, req: ReasonRequest, request: Request,
                            x_principal_token: Optional[str] = Header(None)):
    _auth(request, principal_id, x_principal_token)
    try:
        changed = principals.revoke_own_mandate(principal_id, mandate_id, req.reason)
    except PrincipalError as e:
        raise HTTPException(status_code=e.status, detail=e.message)
    return {"mandate_id": mandate_id, "revoked": True, "already_revoked": not changed}


@router.post("/principals/{principal_id}/freeze")
async def freeze(principal_id: str, req: ReasonRequest, request: Request, x_principal_token: Optional[str] = Header(None)):
    """Panic button: every agent acting for this person is refused until they unfreeze."""
    _auth(request, principal_id, x_principal_token)
    return principals.set_frozen(principal_id, True, req.reason or "frozen by buyer")


@router.post("/principals/{principal_id}/unfreeze")
async def unfreeze(principal_id: str, request: Request, x_principal_token: Optional[str] = Header(None)):
    _auth(request, principal_id, x_principal_token)
    return principals.set_frozen(principal_id, False)


@router.get("/principals/{principal_id}/approvals")
async def my_approvals(principal_id: str, request: Request, x_principal_token: Optional[str] = Header(None), status: str = "PENDING"):
    _auth(request, principal_id, x_principal_token)
    return {"approvals": principals.list_step_ups(principal_id, status)}


@router.post("/principals/{principal_id}/approvals/{approval_id}/decide")
async def decide(principal_id: str, approval_id: str, req: DecideRequest, request: Request,
                 x_principal_token: Optional[str] = Header(None)):
    _auth(request, principal_id, x_principal_token)
    try:
        return principals.decide_step_up(principal_id, approval_id, req.approve, req.otp)
    except PrincipalError as e:
        raise HTTPException(status_code=e.status, detail=e.message)


@router.get("/principals/{principal_id}/notifications")
async def my_notifications(principal_id: str, request: Request, x_principal_token: Optional[str] = Header(None),
                           unread_only: bool = False, limit: int = 50):
    _auth(request, principal_id, x_principal_token)
    return {"notifications": notify.list_feed("principal", principal_id, min(limit, 200), unread_only)}


@router.post("/principals/{principal_id}/notifications/read")
async def read_notifications(principal_id: str, request: Request, x_principal_token: Optional[str] = Header(None)):
    _auth(request, principal_id, x_principal_token)
    return {"marked_read": notify.mark_read("principal", principal_id)}


@router.get("/principals/{principal_id}/activity")
async def my_activity(principal_id: str, request: Request, x_principal_token: Optional[str] = Header(None), limit: int = 50):
    """What my agents bought: one row per order created under any of my mandates."""
    _auth(request, principal_id, x_principal_token)
    conn = get_connection()
    rows = conn.execute(
        "SELECT o.order_id, o.merchant_id, o.agent_id, o.amount_inr, o.status, o.refund_status, o.dispute_status, "
        "o.liability_determination, o.created_at, o.paid_at, o.receipt_jws IS NOT NULL AS has_receipt "
        "FROM orders o JOIN agent_mandates m ON o.mandate_id = m.mandate_id WHERE m.principal_id = ? "
        "ORDER BY o.created_at DESC LIMIT ?", (principal_id, min(limit, 200))).fetchall()
    conn.close()
    return {"orders": [dict(r) for r in rows]}
