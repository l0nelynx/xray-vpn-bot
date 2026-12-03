"""Short-lived, ticket-specific grants issued only in authenticated ticket details."""

import hmac
import os
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import get_secret_key


def internal_token() -> str:
    value = os.getenv("MCP_DASHBOARD_TOKEN", "")
    return value if value.isascii() and len(value) >= 32 else ""


def require_mcp(
    credentials: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False)),
):
    expected = internal_token()
    if (
        not expected
        or not credentials
        or not hmac.compare_digest(credentials.credentials.encode(), expected.encode())
    ):
        raise HTTPException(401, "MCP credentials required", headers={"WWW-Authenticate": "Bearer"})


def ticket_reference(ticket_id: int) -> str | None:
    if not internal_token():
        return None
    return jwt.encode(
        {
            "aud": "support-draft",
            "ticket": ticket_id,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=10),
        },
        get_secret_key(),
        algorithm="HS256",
    )


def authorized_ticket(reference: str) -> int:
    try:
        claims = jwt.decode(
            reference,
            get_secret_key(),
            algorithms=["HS256"],
            audience="support-draft",
            options={"require": ["exp", "ticket"]},
        )
    except jwt.InvalidTokenError:
        raise HTTPException(403, "Copy a fresh ticket reference from Dashboard") from None
    return claims["ticket"]
