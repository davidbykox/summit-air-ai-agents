# Connector and tools

The AI agent reaches the company's calendar through a short list of named actions, such as "find
open times" or "book a visit". It cannot do anything in Jobber that is not on the list, and each
assistant is given only the actions its job needs.

## For developers

One [MCP](https://modelcontextprotocol.io/) server over streamable HTTP, added to GHL as a
[custom MCP connector](https://help.gohighlevel.com/support/solutions/articles/155000008353-custom-mcp-connectors-for-managed-agents-agent-studio)
with a per-tool allowlist. Definitions: [`booking_core/tools.py`](../booking_core/tools.py). The
docstrings there are what the model reads.

| Tool | Does | Lead agents | Reactivation agent |
| ---- | ---- | :---------: | :----------------: |
| `check_service_area` | Is this ZIP served? | yes | |
| `find_or_create_client` | Match or add the customer | yes | |
| `find_open_times` | Free times, signed | yes | yes |
| `book_visit` | Repair, tune-up or emergency | yes | yes |
| `book_estimate` | New system estimate | yes | yes |
| `my_visits` | "Am I booked?" | yes | |
| `get_quote` | Read the customer's quote | | yes |
| `book_reconfirm_visit` | Advisor visit for an old quote | | yes |
| `close_lost` | Record why they said no | | yes |

"Lead agents" are the form and email booking agent and the website chat agent.

The phone receptionist gets its own allowlist (`VOICE_TOOLS` in `tools.py`; the server lists only these in phone-line mode). They take no email, and none of them asks the caller for a phone number to find a visit: the caller is known from caller ID.

| Phone tool | Does |
| ---------- | ---- |
| `check_service_area` | Is this ZIP served? |
| `find_or_create_caller` | Match or add the caller |
| `find_open_times` | Free times, signed |
| `book_visit` | Repair, tune-up or emergency |
| `book_estimate` | New system estimate |
| `reschedule_visit` | Move the caller's booked visit to a time they pick |
| `who_am_i` | "Who am I, am I booked?" Returns the caller's first name and upcoming visits, with the problem for visits booked on the phone from the same number |
| `cancel_visit` | Cancel the caller's next visit of a kind, booked on the phone from the same number, after they say yes |

The booking connector, with six tools ticked:

![The booking connector's tool list](images/tools-booking-agent.png)

The reactivation connector (captured before `my_visits` was added to the server):

![The reactivation connector's tool list](images/tools-reactivation-agent.png)

### Design points

- **Signed slot IDs.** `find_open_times` returns an HMAC-signed token holding start, end, person,
  visit type, lead and expiry. The booking tools accept only that, so a time cannot be invented or
  borrowed from another lead ([slots.py](../booking_core/slots.py)).
- **No tool deletes anything or edits a quote.** A bad turn cannot erase data.
- **Errors are data.** Tools answer `{"ok": false, "error": "SLOT_TAKEN", ...}` with what to offer
  instead ([results.py](../booking_core/results.py)).
- **Rejected arguments are logged, never echoed back.**

### Auth

Default deny ([auth.py](../booking_core/auth.py)). GHL sends a bearer token, compared in constant
time. `/log` uses Basic auth so a browser can open it. Only `/healthz` is open. The server will
not start with a missing or short secret ([server.py](../server.py)).
