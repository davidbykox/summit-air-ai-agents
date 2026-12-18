# How it works

A customer writes in. GoHighLevel (GHL, the marketing system) hands the message to an AI agent.
The agent cannot touch the calendar itself: it asks a small server for open times and asks it to
book one. The server checks every rule and then writes to Jobber, the company's job software.

## The path

```mermaid
flowchart TB
    subgraph demo1["Demo 1: new leads"]
        L[Form or email]
        C[Website chat]
    end
    subgraph demo2["Demo 2: old quotes and past customers"]
        Q[List built from Jobber] --> E[Template emails,<br/>a few people a day]
        E --> R[Customer replies]
    end
    L --> W[Safety check<br/>for gas or CO]
    R --> W
    W --> A[AI agent in GoHighLevel]
    C --> A
    A <-->|named tools| S[This server<br/>enforces the rules]
    S <-->|Jobber API| J[(Jobber<br/>calendar, clients, quotes)]
```

1. **A message arrives:** a web form, the website chat or an email reply.
2. **Safety first.** For form and email, a GHL workflow looks for gas or CO wording before any AI
   runs. In website chat the agent's instructions carry the same rule.
3. **The agent talks.** It asks only for what it is missing.
4. **The server decides.** Area, open times, duplicates and the gas block are checked in code.
5. **Jobber gets the visit,** and every tool call is written to an audit log.

For old quotes, a list is built from Jobber, a few contacts are started each day and GHL sends
the emails. The product is what happens when the customer writes back.

## The phone line

The phone receptionist skips GoHighLevel. A voice platform answers the call and uses the same server through eight of its tools, so every rule above still applies.

```mermaid
flowchart LR
    P[Caller] --> V[Voice platform]
    V <-->|eight tools| S[This server]
    S <-->|Jobber API| J[(Jobber)]
    S -->|label and time only| B[Calendar on the demo page]
```

It has one extra rule: the server sends no text or email, so the booking is confirmed out loud only. [The full story, with screenshots](voice-receptionist.md).

## For developers

| Part | Where | Job |
| ---- | ----- | --- |
| MCP server | [`server.py`](../server.py), [`booking_core/tools.py`](../booking_core/tools.py) | Nine tools, bearer auth, `/log` page |
| Booking rules | [`booking_core/`](../booking_core) | Slots, area, clients, quotes, safety |
| Reactivation | [`reactivation/`](../reactivation) | Lists, daily batch, quote-approved stop |
| Settings | [`settings.yaml`](../settings.yaml) | ZIPs, hours, fees, visit lengths, limits |
| Store | [`booking_core/store.py`](../booking_core/store.py) | SQLite: tokens, bookings, audit log, campaign |
| Prompts | [`prompt/`](../prompt) | Built from the same settings file |

**Jobber is the record** for clients, quotes and the schedule. **GHL is the record** for leads and
conversations. The server keeps only what it needs to be safe and auditable.

**One server process per Jobber account.** The locks that stop two people taking one time live in
that process ([`booking.py`](../booking_core/booking.py)).
