# Decisions and trade-offs

The choices behind the build, and what would change for a real company.

## Why a server of our own, not just GoHighLevel webhooks

GHL's AI can chat but cannot read Jobber's calendar. A webhook could create a record, but the
agent needs answers during the conversation: is this time free, did the booking work? An MCP
server gives it named tools with typed inputs and results it can act on, and gives one place to
enforce rules and log decisions.

## Why the rules are in code, not the prompt

A prompt is a request. Code is a limit. A customer can argue with a model; they cannot argue with
a ZIP code check. It also makes the rules testable without paying for an AI run.

## Why each agent sees only its own tools

Fewer tools means fewer wrong choices, and a new-lead conversation has no way to read someone's
quote or close it as lost.

## Why one process and SQLite

The double-booking guard is a lock inside the server. One process per Jobber account keeps it true
and keeps Jobber's rotating refresh token in one place. Running two would need a shared lock and a
shared token store first.

## Why email and chat, not text messages

Texting US numbers needs
[A2P 10DLC registration](https://help.gohighlevel.com/support/solutions/articles/155000002380-what-is-a2p-10-dlc-brand-and-campaign-registration),
and Summit Air is not a real business. The agent and tools do not depend on the channel.

## For a real client

- **Their Jobber account:** authorize the app, put their ZIPs, hours, fees, visit lengths and staff
  IDs in `settings.yaml`, and regenerate the prompts.
- **Website chat** runs on GHL's Conversation AI agent. Give it the same staff alert, pipeline
  stage and "stop" handling that form and email leads have.
- **A webhook for approved quotes** would stop emails at once instead of within the hour.
- **SMS** under their own registration.
- **Consent and marketing-email rules** reviewed for their market (I am not a lawyer).
- **Monitoring and backups** for the server and its database.
