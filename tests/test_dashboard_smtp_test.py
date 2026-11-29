import asyncio
from unittest.mock import AsyncMock

import httpx
from fastapi import FastAPI

from common_db.mailer import MailerError
from dashboard.backend.auth import create_access_token
from dashboard.backend.routers import app_integrations


def test_smtp_test_permissions_and_transport_errors(session_factory, monkeypatch):
    app = FastAPI()
    app.include_router(app_integrations.router)
    monkeypatch.setattr(app_integrations, "async_session", session_factory)
    monkeypatch.setattr(app_integrations, "refresh_from_session", AsyncMock())
    monkeypatch.setattr(app_integrations, "get_config", lambda: {
        "smtp_host": "smtp.example.org", "smtp_from": "sender@example.org",
    })
    mailer = AsyncMock(side_effect=MailerError("private SMTP diagnostic"))
    monkeypatch.setattr(app_integrations, "send_email", mailer)
    url = "/api/settings/integrations/smtp/test"
    body = {"recipient": "reader@example.org"}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.post(url, json=body)).status_code == 401
            client.headers["Authorization"] = f"Bearer {create_access_token('viewer')}"
            assert (await client.post(url, json=body)).status_code == 403
            admin = app_integrations.get_dashboard_login()
            client.headers["Authorization"] = f"Bearer {create_access_token(admin)}"
            assert (await client.post(url, json={"recipient": "invalid"})).status_code == 422
            mailer.assert_not_awaited()

            response = await client.post(url, json=body)
            assert response.status_code == 502
            assert "private SMTP diagnostic" not in response.text
            mailer.assert_awaited_once()
            assert mailer.await_args.kwargs["to"] == body["recipient"]

    asyncio.run(run())
