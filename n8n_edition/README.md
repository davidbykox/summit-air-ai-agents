# n8n edition

Runs the lead and reactivation agents in n8n instead of GHL's Agent Studio. The server still makes every safety decision; n8n holds only the two credentials below.

![The lead agent workflow](canvas.png)

## Import

1. Create two credentials:
   - **OpenRouter**: an API key with a credit limit.
   - **Header Auth**: name `Authorization`, value `Bearer <MCP_CLIENT_SECRET>`.
2. Import `workflows/lead.json` and `workflows/reactivation.json`.
3. Open each node that shows a credential warning and pick yours.
4. If the server is not at `http://host.docker.internal:8000`, change the URL in **Inbound**, **Reply** and **Booking tools**.

## Server

Run it with `N8N_BRIDGE=1` and the GHL token and location in `.env`. For n8n in Docker on the same machine, also set `PUBLIC_HOST=host.docker.internal`.

## Webhook

GHL posts to `/webhook/summit-lead` or `/webhook/summit-reactivation` with the same `Authorization` header and two values, `contact_id` and `text`.

## After changing a prompt or `settings.yaml`

Run `uv run python -m n8n_edition.build_workflows`, then import again.
