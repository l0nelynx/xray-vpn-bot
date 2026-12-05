"""Exercise the actual HTTP MCP transport and the Dashboard boundary on synthetic data."""

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import socket
from threading import Thread
import time
from unittest.mock import AsyncMock

import httpx
import jwt
import pytest
import uvicorn
from fastapi import FastAPI
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from common_db import Base
from common_db.api_health import utc_iso
from common_db.models import (
    ApiMetricMinute,
    ApiServiceStatus,
    CrmCampaign,
    CrmCampaignDelivery,
    CrmEvent,
    CrmWebhookRule,
    SupportAttachment,
    SupportMessage,
    SupportTicket,
    Transaction,
    User,
)
from dashboard.backend import mcp_access
from dashboard.backend.routers import mcp_reads, support
from services.mcp.server import create_app


TOOLS = {
    "get_service_status", "get_user_counts", "get_support_queue", "get_ticket_context",
    "get_sales_metrics", "get_health_metrics", "list_crm_events", "get_crm_event_history",
    "list_crm_webhooks", "get_user_segments", "get_sales_breakdown", "get_crm_delivery_summary",
}


def seed_reports(db):
    now = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    for i, (days, status, method, amount) in enumerate([
        (1, "delivered", "CRYPTOPAY", 2), (1, "confirmed", "SBP_APAY", 50),
        (1, "confirmed", "BONUS_CREDITS", 100), (1, "pending", "SBP_APAY", 70),
        (2, "confirmed", "SBP_APAY", 25), (2, "confirmed", None, None),
    ]):
        db.add(Transaction(
            transaction_id=f"sale-{i}", vless_uuid="private", user_id=1,
            created_at=(now - timedelta(days=days)).isoformat(), order_status=status,
            delivery_status=1, days_ordered=1, payment_method=method, amount=amount,
        ))
    timestamp = utc_iso()
    historical_day = (now - timedelta(days=10)).isoformat()
    for user_id in range(3, 7):
        db.add(User(id=user_id))
    for order, user_id, method, amount, date, expiry in (
        ("unknown", 2, "SBP_APAY", None, historical_day, None),
        ("free", 3, "FREE", None, historical_day, "2099-01-01"),
        ("old-cash", 4, "SBP_APAY", 20, (now - timedelta(days=90)).isoformat(), None),
        ("undated-cash", 4, "SBP_APAY", 5, None, None),
        ("prior-repeat", 4, "SBP_APAY", 9, (now - timedelta(days=40)).isoformat(), None),
        ("repeat", 4, "TG_STARS", 20, historical_day, None),
        ("legacy", 5, None, 10, historical_day, "2099-01-01"),
        ("wallet", 6, "BONUS_CREDITS", 100, historical_day, None),
        ("zero", 6, "SBP_APAY", 0, historical_day, None),
        ("tie-a", 1, "SBP_APAY", 12, historical_day, None),
        ("tie-b", 1, "SBP_APAY", 15, historical_day, "2099-01-01"),
    ):
        db.add(Transaction(
            transaction_id=order, user_id=user_id, vless_uuid="private", order_status="confirmed",
            delivery_status=1, days_ordered=1, payment_method=method, amount=amount,
            created_at=date, expire_date=expiry, target_rw_id=101 if order == "tie-b" else None,
        ))
    db.add_all([
        ApiMetricMinute(bucket_start=timestamp, service="bot", method="GET", route="/private",
                        status_code=500, request_count=2, duration_sum_ms=5000, duration_max_ms=3000,
                        histogram_json='{"2000":1,"5000":1}'),
        ApiMetricMinute(bucket_start=timestamp, service="miniapp", method="GET", route="/private",
                        status_code=200, request_count=1, duration_sum_ms=50, duration_max_ms=50),
        CrmEvent(id=1, name="Renewal", created_at=timestamp, updated_at=timestamp,
                 message_text="private template"),
        CrmEvent(id=2, name="Old event", enabled=False, created_at=timestamp, updated_at=timestamp),
        CrmWebhookRule(name="Expiry", scope="user", event="user.expired", created_at=timestamp,
                       updated_at=timestamp, webhooks_received=4, messages_sent=3, messages_failed=1),
    ])
    for i, event_id in ((1, 1), (2, None), (3, 1), (4, 2)):
        db.add(CrmCampaign(
            id=i, event_id=event_id, name="Reminder https://private.example",
            created_at=(now - timedelta(days=1 if i != 4 else 3)).isoformat(),
            status="running" if i == 3 else "completed", created_by="private operator", messages_sent=i, messages_failed=1,
            total_targets=i + 1, actions_json='[{"private":"action"}]',
        ))
    for campaign, status in ((1, "sent"), (1, "partial"), (1, "failed"), (3, "pending"),
                             (3, "skipped"), (2, "skipped"), (4, "failed")):
        db.add(CrmCampaignDelivery(campaign_id=campaign, message_status=status, error="private error"))


async def check_reports(call):
    sales = await call("get_sales_metrics", {"period": "yesterday"})
    assert sales["currency"] == "RUB"
    current, previous = sales["current"], sales["previous"]
    assert previous["to"] == current["from"]
    assert (current["revenue"], current["orders"], current["avg_order"]) == (210, 2, 105)
    assert (previous["revenue"], previous["orders"], previous["avg_order"]) == (25, 2, 12.5)
    assert (await call("get_sales_metrics", {"period": "today"}))["current"]["orders"] == 0

    assert (await call("get_health_metrics"))["requests"] == 3
    health = await call("get_health_metrics", {"window": "1h", "service": "bot"})
    assert (health["requests"], health["server_errors"], health["error_rate"]) == (2, 2, 100)
    assert health["avg_ms"] == 2500 and health["last_telemetry_at"]
    assert "private" not in str(health)
    empty = await call("get_health_metrics", {"service": "dashboard"})
    assert empty["requests"] == 0 and empty["success_rate"] is None and empty["p95_ms"] is None

    events = await call("list_crm_events", {"enabled": False})
    assert [r["id"] for r in events["items"]] == [2]
    assert "message_text" not in (await call("list_crm_events"))["items"][0]
    runs = await call("get_crm_event_history", {"event_id": 1, "limit": 1})
    run, = runs["items"]
    assert (run["id"], run["total_targets"], run["messages_sent"], run["messages_failed"]) == (3, 4, 3, 1)
    assert run["name"] == "Reminder [redacted]" and "private" not in str(run)
    page = await call("get_crm_event_history", {"event_id": 1, "limit": 1, "before_id": runs["next_before_id"]})
    assert [r["id"] for r in page["items"]] == [1] and page["next_before_id"] is None
    assert [r["event_id"] for r in (await call("get_crm_event_history"))["items"]] == [2, 1, None, 1]
    assert (await call("get_crm_event_history", {"event_id": 99}))["items"] == []
    webhook, = (await call("list_crm_webhooks", {"enabled": True}))["items"]
    assert (webhook["event"], webhook["webhooks_received"], webhook["messages_failed"]) == ("user.expired", 4, 1)
    assert "actions_json" not in webhook


async def check_analysis_reports(call):
    segments = await call("get_user_segments")
    counts = {(s["active_paid"], s["cash_history"]): s["users"] for s in segments["segments"]}
    assert counts == {(active, history): 1 for active in (True, False)
                      for history in ("none_observed", "unknown", "confirmed")}
    users = await call("get_user_counts")
    assert sum(counts.values()) == segments["total"] == users["total"]
    assert sum(count for (active, _), count in counts.items() if active) == users["active_paid"]

    daily = await call("get_sales_breakdown")
    totals = await call("get_sales_metrics")
    assert daily["currency"] == "RUB" and daily["date_field"] == "created_at"
    for window in ("current", "previous"):
        days = daily[window]["days"]
        rows = [day[key] for day in days for key in ("first", "repeat", "other")]
        assert sum(row["orders"] for row in rows) == totals[window]["orders"]
        assert sum(row["revenue"] for row in rows) == pytest.approx(totals[window]["revenue"])
        assert any(all(day[key]["orders"] == 0 for key in ("first", "repeat", "other")) for day in days)
    sample_date = (datetime.now() - timedelta(days=10)).date().isoformat()
    sample, = [day for day in daily["current"]["days"] if day["date"] == sample_date]
    assert sample["first"] == {"orders": 1, "revenue": 12}
    assert sample["repeat"] == {"orders": 2, "revenue": 41}
    assert sample["other"] == {"orders": 4, "revenue": 10}
    yesterday = await call("get_sales_breakdown", {"period": "yesterday"})
    assert yesterday["previous"]["to"] == yesterday["current"]["from"]
    assert len(yesterday["current"]["days"]) == len(yesterday["previous"]["days"]) == 1
    assert yesterday["current"]["days"][0]["repeat"] == {"orders": 2, "revenue": 210}
    assert sum(day["repeat"]["orders"] for day in daily["previous"]["days"]) == 1
    extended = await call("get_sales_breakdown", {"period": "6month"})
    oldest_date = (datetime.now() - timedelta(days=90)).date().isoformat()
    oldest, = [day for day in extended["current"]["days"] if day["date"] == oldest_date]
    assert oldest["other"] == {"orders": 1, "revenue": 20}

    summary = await call("get_crm_delivery_summary", {"period": "yesterday"})
    event, manual = summary["items"]
    assert event["event_id"] == 1 and event["runs"] == {"running": 1, "completed": 1}
    assert event["deliveries"] == dict(sent=1, partial=1, failed=1, skipped=1, pending=1, unknown=0)
    assert (event["errors"], event["attempts"], event["error_rate"]) == (2, 3, pytest.approx(2 / 3))
    assert manual["event_id"] is None and manual["attempts"] == 0 and manual["error_rate"] is None
    filtered = await call("get_crm_delivery_summary", {"period": "yesterday", "event_id": 1})
    assert filtered["items"] == [event]
    assert (await call("get_crm_delivery_summary", {"event_id": 99}))["items"] == []
    assert "private" not in str(summary)


@contextmanager
def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(5)


def test_ticket_and_aggregate_tools_over_http(tmp_path, monkeypatch):
    internal, client_token = "internal-" * 5, "external-" * 5
    monkeypatch.setenv("MCP_DASHBOARD_TOKEN", internal)
    monkeypatch.setenv("XRAY_MCP_TOKEN", client_token)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'mcp.sqlite'}")
    factory = async_sessionmaker(engine)
    for module in (support, mcp_reads, mcp_reads.stats):
        monkeypatch.setattr(module, "async_session", factory)
    monkeypatch.setattr(mcp_reads.stats, "get_rates", AsyncMock(return_value={"USD": 80, "RUB": 1, "STAR": 1.3}))

    async def seed():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as db:
            db.add_all([User(id=1, tg_id=2, email="hidden@example.org"), User(id=2, tg_id=1)])
            seed_reports(db)
            for i, state in ((1, "in_progress"), (2, "waiting_user")):
                db.add(
                    SupportTicket(
                        id=i,
                        user_id=i,
                        subject="VPN example.org/path",
                        message="Initial",
                        status=state,
                        created_at=utc_iso(),
                        updated_at=utc_iso(),
                    )
                )
            db.add_all(
                [
                    SupportMessage(
                        id=1,
                        ticket_id=1,
                        sender="user",
                        text="Missing VPN https://example.invalid/x",
                        created_at=utc_iso(),
                    ),
                    SupportMessage(
                        id=2, ticket_id=1, sender="note", text="InternalOnly", created_at=utc_iso()
                    ),
                    SupportMessage(
                        id=3, ticket_id=2, sender="user", text="OtherCustomer", created_at=utc_iso()
                    ),
                    SupportAttachment(
                        id=1,
                        message_id=1,
                        original_filename="SensitiveImage",
                        stored_path="StoredImage",
                        mime_type="image/png",
                        size_bytes=123,
                        created_at=utc_iso(),
                    ),
                    Transaction(
                        transaction_id="private-order",
                        user_id=1,
                        target_rw_id=102,
                        vless_uuid="private-uuid",
                        order_status="delivered",
                        delivery_status=1,
                        days_ordered=1,
                        expire_date="2099-01-01",
                    ),
                    ApiServiceStatus(
                        service="bot",
                        checked_at=utc_iso(),
                        is_healthy=False,
                        last_error="private error",
                    ),
                    ApiServiceStatus(
                        service="miniapp", checked_at="2020-01-01T00:00:00Z", is_healthy=True
                    ),
                ]
            )
            await db.commit()

    asyncio.run(seed())
    dashboard = FastAPI()
    dashboard.include_router(mcp_reads.router)
    dashboard.include_router(support.router)
    dashboard.include_router(mcp_reads.stats.router)
    from dashboard.backend.auth import create_access_token

    operator = {"Authorization": f"Bearer {create_access_token('operator')}"}
    external = {"Authorization": f"Bearer {client_token}"}

    async def check_tools(url, reference):
        async with httpx.AsyncClient(headers=external, trust_env=False) as http:
            async with streamable_http_client(url, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    assert {t.name for t in tools} == TOOLS
                    assert all(t.annotations.readOnlyHint for t in tools)

                    async def call(name, args=None):
                        result = await session.call_tool(name, args or {})
                        assert not result.isError, result.content
                        return json.loads(result.content[0].text)

                    await check_reports(call)
                    await check_analysis_reports(call)
                    for name, args in (
                        ("get_sales_metrics", {"period": "unknown"}),
                        ("get_sales_breakdown", {"period": "unknown"}),
                        ("get_crm_delivery_summary", {"event_id": 0}),
                        ("get_health_metrics", {"service": "unknown"}),
                        ("list_crm_events", {"limit": 51}),
                        ("get_crm_event_history", {"event_id": 0}),
                    ):
                        assert (await session.call_tool(name, args)).isError
                    assert await call("get_user_counts") == {"total": 6, "active_paid": 3}
                    assert await call("get_support_queue") == {
                        "needs_reply": 1,
                        "waiting_user": 1,
                        "active": 2,
                        "closed": 0,
                    }
                    health = await call("get_service_status")
                    assert health["bot"]["state"] == "unhealthy"
                    assert health["miniapp"]["state"] == health["dashboard"]["state"] == "unknown"
                    assert "private error" not in str(health)
                    detail = await call("get_ticket_context", {"reference": reference})
                    assert detail["messages"] == [
                        {"sender": "user", "text": "Missing VPN [redacted]"}
                    ]
                    assert detail["subject"] == "VPN [redacted]"
                    assert detail["has_active_paid_transaction"] is True
                    for marker in (
                        "InternalOnly",
                        "OtherCustomer",
                        "StoredImage",
                        "SensitiveImage",
                        "example.org",
                        "private-",
                    ):
                        assert marker not in str(detail)
                    assert (
                        await session.call_tool("get_ticket_context", {"reference": "2"})
                    ).isError

    try:
        with serve(dashboard) as backend:
            with httpx.Client(base_url=backend, trust_env=False) as http:
                assert http.get("/internal/mcp/users", headers=external).status_code == 401
                assert http.get("/internal/mcp/users", headers=operator).status_code == 401
                internal_auth = {"Authorization": f"Bearer {internal}"}
                report = http.get("/api/stats/summary?period=yesterday", headers=operator).json()
                assert report["revenue"] == {"value": 210, "prev": 25}
                assert report["orders"] == {"value": 2, "prev": 2}
                assert report["avg_order"] == {"value": 105, "prev": 12.5}
                for path in ("sales", "health", "crm/events", "crm/history", "crm/webhooks",
                             "sales/breakdown", "users/segments", "crm/delivery-summary"):
                    assert http.get(f"/internal/mcp/{path}", headers=external).status_code == 401
                assert http.get("/internal/mcp/crm/history?before_id=0", headers=internal_auth).status_code == 422
                assert http.get("/api/support/tickets/1", headers=internal_auth).status_code in (
                    401,
                    403,
                )
                before = http.get("/api/support/tickets/1", headers=operator).json()
                reference = before["draft_reference"]
                expired = jwt.encode(
                    {
                        "aud": "support-draft",
                        "ticket": 2,
                        "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
                    },
                    mcp_access.get_secret_key(),
                    algorithm="HS256",
                )
                for bad in (expired, create_access_token("operator"), reference + "invalid"):
                    assert (
                        http.post(
                            "/internal/mcp/ticket-context",
                            headers=internal_auth,
                            json={"reference": bad},
                        ).status_code
                        == 403
                    )
                monkeypatch.setenv("DASHBOARD_INTERNAL_URL", backend)
                with serve(create_app()) as mcp:
                    for headers in ({}, internal_auth):
                        assert (
                            httpx.post(mcp + "/mcp", headers=headers, trust_env=False).status_code
                            == 401
                        )
                    asyncio.run(check_tools(mcp + "/mcp", reference))
                after = http.get("/api/support/tickets/1", headers=operator).json()
                for key in ("status", "last_message_id", "unread", "messages"):
                    assert after[key] == before[key]
                monkeypatch.delenv("MCP_DASHBOARD_TOKEN")
                assert http.get("/internal/mcp/users", headers=internal_auth).status_code == 401
                assert (
                    http.get("/api/support/tickets/1", headers=operator).json()["draft_reference"]
                    is None
                )
    finally:
        asyncio.run(engine.dispose())


@pytest.mark.parametrize(
    "value",
    [
        "vless://something",
        "https://example.org",
        "пример.рф/секрет",
        "foo@example.com",
        "password: private",
        "Bearer abc",
        "123456789:AA_secret",
        "app://private",
        "eyJheader.eyJbody.signature",
        "data:image/png;base64,AAA",
    ],
)
def test_excerpt_removes_credentials_and_links(value):
    assert mcp_reads.excerpt(value) == "[redacted]"


@pytest.mark.parametrize(
    "configured,host,origin,expected",
    [
        ("panel.example", "panel.example", None, 200),
        ("panel.example", "panel.example", "https://panel.example", 200),
        ("panel.example", "other.example", None, 421),
        ("panel.example", "panel.example", "https://other.example", 403),
        ("", "panel.example", None, 421),
        ("", "127.0.0.1:8765", None, 200),
    ],
)
def test_proxy_host_and_origin(monkeypatch, configured, host, origin, expected):
    from starlette.testclient import TestClient

    token = "external-" * 5
    monkeypatch.setenv("XRAY_MCP_TOKEN", token)
    monkeypatch.setenv("MCP_DASHBOARD_TOKEN", "internal-" * 5)
    monkeypatch.setenv("MCP_PUBLIC_HOST", configured)
    headers = {"Host": host, "Authorization": f"Bearer {token}",
               "Accept": "application/json, text/event-stream"}
    if origin:
        headers["Origin"] = origin
    with TestClient(create_app()) as client:
        response = client.post("/mcp", headers=headers,
                               json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response.status_code == expected
    if expected == 200:
        assert {tool["name"] for tool in response.json()["result"]["tools"]} == TOOLS


def test_server_requires_independent_tokens(monkeypatch):
    monkeypatch.delenv("XRAY_MCP_TOKEN", raising=False)
    monkeypatch.delenv("MCP_DASHBOARD_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        create_app()
    for name in ("XRAY_MCP_TOKEN", "MCP_DASHBOARD_TOKEN"):
        monkeypatch.setenv(name, "same" * 10)
    with pytest.raises(RuntimeError):
        create_app()
