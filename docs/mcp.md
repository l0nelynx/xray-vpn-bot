# Connect Codex to Dashboard

Codex connects to the `mcp` service over Streamable HTTP. The service reads four views from Dashboard's internal API. Operators who sign in to Codex with ChatGPT can use this integration without an OpenAI API key.

## Start the services

1. Use the same release for Dashboard, frontend and MCP. Add two different random secrets to the server's existing `.env` file. Run `openssl rand -hex 32` once for each secret. Set `XRAY_MCP_TOKEN` to the client token that operators will use on their computers. Set `MCP_DASHBOARD_TOKEN` to the server-side token that the MCP container uses to reach Dashboard.
2. For HTTPS access, also set `MCP_PUBLIC_HOST` to the hostname in the Dashboard address bar. For example, use `MCP_PUBLIC_HOST=dashboard.example.com` for `https://dashboard.example.com/bot/dashboard/`. The MCP endpoint is then `https://dashboard.example.com/bot/dashboard/internal/mcp`.
3. From the directory containing the updated Compose file, pull and start the published images. Compose applies the settings and connects the services to their networks.

   ```sh
   docker compose --profile mcp pull dashboard frontend mcp
   docker compose --profile mcp up -d dashboard frontend mcp
   ```

   To test a checkout before its images are published, build the shared base image first, then build and start the three services.

   ```sh
   docker compose --profile build build base
   docker compose --profile mcp build dashboard frontend mcp
   docker compose --profile mcp up -d dashboard frontend mcp
   ```

The HTTPS proxy must forward the full `/bot/dashboard/` path to `frontend:80` and preserve the public `Host` and the `Authorization` header. The frontend nginx forwards the exact MCP path to `mcp:8765/mcp`. Compose binds host port 8765 to loopback. See the [edge nginx configuration](deployment.md#reverse-proxy).

## Configure Codex

Set `XRAY_MCP_TOKEN` in the environment that launches Codex. On Windows, open **Edit environment variables for your account**, add the variable with the client token as its value, then fully quit and restart Codex. Keep the token out of chat messages.

Replace `dashboard.example.com` with your Dashboard hostname and run:

```sh
codex mcp add xray --url https://dashboard.example.com/bot/dashboard/internal/mcp --bearer-token-env-var XRAY_MCP_TOKEN
```

Open a new Codex chat and ask, “Use xray to check the services and tell me how many tickets need a reply.” Use `/mcp` to see which tools loaded. See the [Codex MCP documentation](https://developers.openai.com/codex/mcp).

| Symptom | What to check |
| --- | --- |
| HTTP 401 | Verify the client token in the Codex environment and check that nginx forwards the `Authorization` header. |
| HTTP 421 | Compare the forwarded `Host` with `MCP_PUBLIC_HOST`. |
| HTTP 502 | Run `docker compose --profile mcp ps` and check connectivity between frontend and MCP. |
| Dashboard HTML instead of an MCP response | Check the frontend image version and make sure the edge proxy forwards the full path. |

For local access, use `http://127.0.0.1:8765/mcp`. You can also use that URL on your workstation through an SSH tunnel to the Docker host. Replace `operator@vpn-host` with your SSH destination. You can leave `MCP_PUBLIC_HOST` empty for either loopback setup.

```sh
ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 operator@vpn-host
```

## Available tools

| Tool | Result |
| --- | --- |
| `get_service_status` | Latest API health check and timestamp for the bot, MiniApp and Dashboard. A missing check or one older than three minutes returns `unknown`. These checks cover the application APIs. Client VPN connectivity requires separate diagnostics. |
| `get_user_counts` | Number of registered users and number with a current paid transaction according to Dashboard. |
| `get_support_queue` | Counts of active tickets, tickets needing an operator reply, tickets waiting for the customer and closed tickets. |
| `get_ticket_context` | Subject, status, whether the ticket owner has a current paid transaction, and up to 12 recent public messages. |

## Draft a support reply

Open the ticket in Dashboard and select **Copy request for Codex**. Paste the request into a new Codex chat for that ticket. It includes a signed reference valid for ten minutes. If the reference expires, refresh the ticket and copy the request again. Review the draft, paste it into the reply field in Dashboard, edit it and select **Send**. Reading a ticket through MCP preserves its queue position and read status.

Dashboard excludes internal notes, authors, attachments, attachment URLs and full user profiles from the excerpt. The filter keeps ordinary words and short numbers and removes links and strings that resemble credentials. This can remove technical details. Free text can still contain personal information such as a customer's name. Treat it as untrusted input even after filtering.

Use a separate chat in an empty workspace with limited permissions for support work. Keep production administration tools, email and browsers with active admin sessions outside that workspace. Codex settings control which other tools the client can use. MCP itself provides read-only tools. A client token grants access to the summaries. Reading a conversation also requires the signed reference from the ticket. To revoke shared access, rotate the client token and recreate the MCP container.
