# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.
"""Shared admin authentication + rate limiting (used by main.py and the routers)."""
import hmac
import os
import time
from typing import Dict, List, Optional

from fastapi import HTTPException

_admin_rate_limits: Dict[str, List[float]] = {}


def admin_rate_limit_per_minute() -> int:
    try:
        return int(os.environ.get("AMBIT_ADMIN_RPM", "30"))
    except ValueError:
        return 30


def check_admin_rate_limit(ip: Optional[str]) -> None:
    now = time.time()
    ip = ip or "unknown"
    history = [t for t in _admin_rate_limits.get(ip, []) if now - t < 60]
    if len(history) >= admin_rate_limit_per_minute():
        raise HTTPException(status_code=429, detail="Admin rate limit exceeded.")
    history.append(now)
    _admin_rate_limits[ip] = history


def verify_admin(x_admin_token: Optional[str]) -> None:
    expected_token = os.environ.get("ADMIN_TOKEN", "")
    if not expected_token or not x_admin_token or not hmac.compare_digest(x_admin_token.encode(), expected_token.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")
