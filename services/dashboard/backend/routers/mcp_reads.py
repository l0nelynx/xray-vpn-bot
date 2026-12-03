"""Read-only projections for MCP. Raw admin responses never cross this boundary."""

import re
import unicodedata
from datetime import datetime, timedelta, timezone

from common_db.models import ApiServiceStatus, SupportMessage, SupportTicket, User
from common_db.repo import support, users
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..database.session import async_session
from ..mcp_access import authorized_ticket, require_mcp
from .api_health import SERVICES

router = APIRouter(
    prefix="/internal/mcp", dependencies=[Depends(require_mcp)], include_in_schema=False
)

# Only ordinary words and short numbers survive. URLs (including bare domains),
# handles, encoded blobs and VPN credentials are discarded as whole tokens.
_WORD = re.compile(r"""[«"'(]?([^\W\d_]{1,28}|[0-9]{1,3})[.,!?…:;»"')]*""")
_CREDENTIAL = re.compile(
    r"(?i)(?:\b(?:bearer|password|passwd|secret|token|api[ _-]?key|private[ _-]?key|пароль|токен|ключ)\b"
    r"|-----BEGIN |(?:data|otpauth):|\b(?:vless|vmess|trojan|ss|ssr|wireguard)://)"
)


def excerpt(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "")
    if _CREDENTIAL.search(value):
        return "[redacted]"
    words = []
    for token in value.split():
        word = token if _WORD.fullmatch(token) else "[redacted]"
        if word != "[redacted]" or not words or words[-1] != word:
            words.append(word)
    return " ".join(words)[:1000]


@router.get("/status")
async def service_status():
    async with async_session() as session:
        rows = (
            await session.execute(
                select(
                    ApiServiceStatus.service,
                    ApiServiceStatus.is_healthy,
                    ApiServiceStatus.checked_at,
                ).where(ApiServiceStatus.service.in_(SERVICES))
            )
        ).all()
    snapshots = {row.service: row for row in rows}
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=3)
    result = {}
    for name in SERVICES:
        row = snapshots.get(name)
        state = "unknown"
        if row and datetime.fromisoformat(row.checked_at.replace("Z", "+00:00")) >= cutoff:
            state = "healthy" if row.is_healthy else "unhealthy"
        result[name] = {"state": state, "checked_at": row.checked_at if row else None}
    return result


@router.get("/users")
async def user_counts():
    async with async_session() as session:
        return {
            "total": await users.count_users(session),
            "active_paid": await users.count_paid_users(session),
        }


@router.get("/queue")
async def support_queue():
    async with async_session() as session:
        return await support.queue_counts(session)


class DraftRequest(BaseModel):
    reference: str = Field(min_length=1, max_length=1024)


@router.post("/ticket-context")
async def ticket_context(body: DraftRequest):
    ticket_id = authorized_ticket(body.reference)
    async with async_session() as session:
        ticket = (
            await session.execute(
                select(
                    SupportTicket.user_id,
                    SupportTicket.subject,
                    SupportTicket.message,
                    SupportTicket.status,
                ).where(SupportTicket.id == ticket_id)
            )
        ).one_or_none()
        if ticket is None:
            raise HTTPException(404, "Ticket no longer exists")
        # Fetch one extra row to report a truncated history. Never load notes or files.
        rows = (
            await session.execute(
                select(SupportMessage.sender, SupportMessage.text)
                .where(
                    SupportMessage.ticket_id == ticket_id,
                    SupportMessage.sender.in_(("user", "admin")),
                )
                .order_by(SupportMessage.id.desc())
                .limit(13)
            )
        ).all()
        paid = await session.scalar(
            select(User.id.in_(users.active_paid_user_ids_subquery())).where(
                User.id == ticket.user_id
            )
        )
    messages = [{"sender": row.sender, "text": excerpt(row.text)} for row in reversed(rows[:12])]
    if not messages and ticket.message:
        messages.append({"sender": "user", "text": excerpt(ticket.message)})
    return {
        "ticket_id": ticket_id,
        "subject": excerpt(ticket.subject),
        "status": ticket.status,
        "has_active_paid_transaction": paid,
        "messages": messages,
        "earlier_messages_omitted": len(rows) > 12,
    }
