# Connect Codex to Dashboard

Codex connects to the `mcp` service over Streamable HTTP. The service reads sales, API health, CRM and support data through Dashboard's internal API. Operators who sign in to Codex with ChatGPT can use this integration without an OpenAI API key.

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
| `get_sales_metrics` | Revenue and average order value in RUB, paid order count and exact time boundaries for the selected period and the preceding window of equal length. Both windows use Dashboard's exchange rates and exclude bonus-credit payments. |
| `get_sales_breakdown` | Daily order counts and RUB revenue for first purchases, repeat purchases and other orders included in Dashboard sales. Includes both comparison windows and days with zero orders. |
| `get_crm_delivery_summary` | Campaign counts by status and recipient delivery outcomes grouped by event for the selected period. Optionally filter by `event_id`. |
| `get_health_metrics` | Recorded API requests, requests per second, 4xx/5xx counts and rates, average and percentile latency in milliseconds, dropped telemetry events and the last telemetry timestamp. With zero observed requests, percentages and latencies are null. |
| `get_service_status` | Latest API health check and timestamp for the bot, MiniApp and Dashboard. A missing check or one older than three minutes returns `unknown`. These checks cover the application APIs. Client VPN connectivity requires separate diagnostics. |
| `list_crm_events` | Scheduled events with ID, name, enabled state, UTC schedule, last run and next run. Optionally filter by `enabled`. |
| `get_crm_event_history` | Campaign records from Dashboard's CRM History with status, timestamps, audience size, message and perk counters. Pass an `event_id` from `list_crm_events` for one event. Omitting it includes manual campaigns. |
| `list_crm_webhooks` | Webhook rules with trigger, enabled state and cumulative counters for webhooks received and messages sent or failed. Optionally filter by `enabled`. |
| `get_user_counts` | Number of registered users and number with a current paid transaction according to Dashboard. |
| `get_user_segments` | Six counts combining current paid-order status with lifetime cash purchase history. The counts sum to the registered user total at the snapshot time. |
| `get_support_queue` | Counts of active tickets, tickets needing an operator reply, tickets waiting for the customer and closed tickets. |
| `get_ticket_context` | Subject, status, whether the ticket owner has a current paid transaction, and up to 12 recent public messages. |

Sales periods are `today`, `yesterday`, `week`, `month` (default) and `6month`. Dashboard uses its server clock. The last three periods include today and the preceding 6, 29 or 179 days respectively. Each window includes its start and excludes its end. API health accepts `1h`, `6h`, `24h` (default), `7d`, `30d` or `90d`. Omit `service` for combined traffic, or specify `bot`, `dashboard` or `miniapp`.

The CRM event list, campaign history and webhook list return the newest IDs first. The default page contains up to 20 items. Set `limit` to 1–50 and pass `next_before_id` as `before_id` with the same filters to read the next page. A null cursor marks the end. CRM names use the same text filter as ticket excerpts. The tools omit recipient records, message templates, action payloads and operator identities. Webhook counters cover the lifetime of a rule. Campaign history covers recorded campaigns, including in-progress runs.

### Reading the analysis reports

- **Users.** A cash purchase requires a confirmed or delivered order with a positive amount and a known monetary payment method. One such order establishes `confirmed` history. In its absence, an eligible order with a missing amount or an unrecognized method can yield `unknown`. Free and bonus-credit orders alone yield `none_observed`. The independent `active_paid` flag uses the same expiry and status rules as `get_user_counts`.
- **Sales.** Both windows use order `created_at`, Dashboard rates and the same order population as `get_sales_metrics`. Purchase order is determined across the user's recorded history, including purchases before the report period. The transaction ID breaks timestamp ties. An undated cash purchase makes the earliest dated purchase ambiguous. That dated order goes into `other`, alongside free, zero-value and incomplete orders included in Dashboard sales. Bonus-credit orders are excluded throughout. Each daily category is rounded to kopecks, so summing displayed amounts can yield a rounding difference from the period total.
- **CRM.** The summary selects campaigns by creation time and counts the delivery records available when queried. The group with `event_id: null` contains campaigns without an event link. `attempts = sent + partial + failed`; `errors = partial + failed`. The `error_rate` is a fraction or `null` for zero attempts. Skipped and pending records stay visible. A running campaign can still have recipients with no delivery record. Use the event list and campaign history to inspect a group's schedule and runs.

Try these requests in a Codex chat after updating Dashboard and MCP:

- “Use xray to compare this week's revenue, paid orders and average order value with the previous window.”
- “Check the bot API over the last six hours. Show request volume, server errors and p95 latency, then check its latest health probe.”
- “List enabled CRM events. For the renewal reminder, show the last five runs with delivery and failure counts.”
- “For the last month, show the six user segment counts as of today, chart daily first and repeat purchases, and rank CRM events by error count and rate. Show the attempt counts beside the rates.”

## Draft a support reply

Open the ticket in Dashboard and select **Copy request for Codex**. Paste the request into a new Codex chat for that ticket. It includes a signed reference valid for ten minutes. If the reference expires, refresh the ticket and copy the request again. Review the draft, paste it into the reply field in Dashboard, edit it and select **Send**. Reading a ticket through MCP preserves its queue position and read status.

Dashboard excludes internal notes, authors, attachments, attachment URLs and full user profiles from the excerpt. The filter keeps ordinary words and short numbers and removes links and strings that resemble credentials. This can remove technical details. Free text can still contain personal information such as a customer's name. Treat it as untrusted input even after filtering.

Use a separate chat in an empty workspace with limited permissions for support work. Keep production administration tools, email and browsers with active admin sessions outside that workspace. Codex settings control which other tools the client can use. MCP itself provides read-only tools. Each holder of the client token can read sales, API health, CRM history and the other summaries. Reading a conversation also requires the signed reference from the ticket. To revoke shared access, rotate the client token and recreate the MCP container.
