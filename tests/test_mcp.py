"""Exercise the actual HTTP MCP transport and the Dashboard boundary on synthetic data."""

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import socket
from threading import Thread
import time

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
    ApiServiceStatus,
    SupportAttachment,
    SupportMessage,
    SupportTicket,
    Transaction,
    User,
)
from dashboard.backend import mcp_access
from dashboard.backend.routers import mcp_reads, support
from services.mcp.server import create_app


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
    for module in (support, mcp_reads):
        monkeypatch.setattr(module, "async_session", factory)

    async def seed():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as db:
            db.add_all([User(id=1, tg_id=2, email="hidden@example.org"), User(id=2, tg_id=1)])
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
    from dashboard.backend.auth import create_access_token

    operator = {"Authorization": f"Bearer {create_access_token('operator')}"}
    external = {"Authorization": f"Bearer {client_token}"}

    async def check_tools(url, reference):
        async with httpx.AsyncClient(headers=external, trust_env=False) as http:
            async with streamable_http_client(url, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    assert {t.name for t in tools} == {
                        "get_service_status",
                        "get_user_counts",
                        "get_support_queue",
                        "get_ticket_context",
                    }
                    assert all(t.annotations.readOnlyHint for t in tools)

                    async def call(name, args=None):
                        result = await session.call_tool(name, args or {})
                        assert not result.isError, result.content
                        return json.loads(result.content[0].text)

                    assert await call("get_user_counts") == {"total": 2, "active_paid": 1}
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
        assert len(response.json()["result"]["tools"]) == 4


def test_server_requires_independent_tokens(monkeypatch):
    monkeypatch.delenv("XRAY_MCP_TOKEN", raising=False)
    monkeypatch.delenv("MCP_DASHBOARD_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        create_app()
    for name in ("XRAY_MCP_TOKEN", "MCP_DASHBOARD_TOKEN"):
        monkeypatch.setenv(name, "same" * 10)
    with pytest.raises(RuntimeError):
        create_app()
