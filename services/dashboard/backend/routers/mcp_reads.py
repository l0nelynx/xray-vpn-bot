"""Read-only projections for MCP. Raw admin responses never cross this boundary."""

import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from common_db.models import (
    ApiServiceStatus, CrmCampaign, CrmEvent, CrmWebhookRule, SupportMessage, SupportTicket, User,
)
from common_db.repo import support, users
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import mcp_reports
from ..database.session import async_session
from ..mcp_access import authorized_ticket, require_mcp
from . import stats
from .api_health import SERVICES, traffic_summary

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


SalesPeriod = Literal["today", "yesterday", "week", "month", "6month"]


@router.get("/sales")
async def sales(period: SalesPeriod = "month"):
    rates = await stats.get_rates()
    async with async_session() as session:
        return await stats.sales_metrics(session, rates, period)


@router.get("/sales/breakdown")
async def sales_breakdown(period: SalesPeriod = "month"):
    rates = await stats.get_rates()
    async with async_session() as session:
        return await mcp_reports.sales_breakdown(session, rates, period)


@router.get("/health")
async def health(
    window: Literal["1h", "6h", "24h", "7d", "30d", "90d"] = "24h",
    service: Literal["miniapp", "bot", "dashboard"] | None = None,
):
    async with async_session() as session:
        metrics = await traffic_summary(session, window, service)
    if not metrics["requests"]:
        for key in metrics:
            if key.endswith(("_rate", "_ms")):
                metrics[key] = None
    return {"window": window, "service": service, **metrics}


PageSize = Annotated[int, Query(ge=1, le=50)]
OptionalRecordId = Annotated[int | None, Query(ge=1, le=2**63 - 1)]


@router.get("/crm/delivery-summary")
async def crm_delivery_summary(period: SalesPeriod = "month", event_id: OptionalRecordId = None):
    async with async_session() as session:
        return await mcp_reports.crm_delivery_summary(session, period, event_id)


async def _crm_page(query, id_column, before_id, limit):
    if before_id is not None:
        query = query.where(id_column < before_id)
    async with async_session() as session:
        result = await session.execute(query.order_by(id_column.desc()).limit(limit + 1))
        rows = result.mappings().all()
    return {
        "items": [{**row, "name": excerpt(row["name"])} for row in rows[:limit]],
        "next_before_id": rows[limit - 1]["id"] if len(rows) > limit else None,
    }


@router.get("/crm/events")
async def crm_events(
    enabled: bool | None = None, before_id: OptionalRecordId = None, limit: PageSize = 20,
):
    query = select(
        CrmEvent.id, CrmEvent.name, CrmEvent.enabled, CrmEvent.frequency, CrmEvent.weekday,
        CrmEvent.run_at_time, CrmEvent.last_run_at, CrmEvent.next_run_at,
    )
    if enabled is not None:
        query = query.where(CrmEvent.enabled == enabled)
    return await _crm_page(query, CrmEvent.id, before_id, limit)


@router.get("/crm/history")
async def crm_history(
    event_id: OptionalRecordId = None, before_id: OptionalRecordId = None, limit: PageSize = 20,
):
    query = select(
        CrmCampaign.id, CrmCampaign.event_id, CrmCampaign.name, CrmCampaign.status,
        CrmCampaign.created_at, CrmCampaign.started_at, CrmCampaign.completed_at,
        CrmCampaign.total_targets, CrmCampaign.messages_sent, CrmCampaign.messages_failed,
        CrmCampaign.perks_applied, CrmCampaign.perks_failed,
    )
    if event_id is not None:
        query = query.where(CrmCampaign.event_id == event_id)
    return await _crm_page(query, CrmCampaign.id, before_id, limit)


@router.get("/crm/webhooks")
async def crm_webhooks(
    enabled: bool | None = None, before_id: OptionalRecordId = None, limit: PageSize = 20,
):
    query = select(
        CrmWebhookRule.id, CrmWebhookRule.name, CrmWebhookRule.enabled,
        CrmWebhookRule.scope, CrmWebhookRule.event, CrmWebhookRule.webhooks_received,
        CrmWebhookRule.messages_sent, CrmWebhookRule.messages_failed,
    )
    if enabled is not None:
        query = query.where(CrmWebhookRule.enabled == enabled)
    return await _crm_page(query, CrmWebhookRule.id, before_id, limit)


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


@router.get("/users/segments")
async def user_segments():
    async with async_session() as session:
        return await mcp_reports.user_segments(session)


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
