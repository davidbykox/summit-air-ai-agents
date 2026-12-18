# Summit Air HVAC: AI that books into Jobber

**Try it: [call the Summit Air demo line](https://davidbykox.github.io/summit-air-ai-agents/).** An AI receptionist answers, finds a time that is really free in Jobber, and books your visit while you talk. Your booking then appears on a calendar on the page.

[![CI](https://github.com/davidbykox/summit-air-ai-agents/actions/workflows/ci.yml/badge.svg)](https://github.com/davidbykox/summit-air-ai-agents/actions/workflows/ci.yml)

![The demo page: the phone number, things to say, and a safety note](docs/images/voice-page-top.jpg)

An HVAC (heating and cooling) company loses work in three places: calls nobody picks up, new leads nobody answers in time, and old quotes nobody follows up. These AI assistants cover all three and put the visit straight on the company's calendar in Jobber, its job software. The AI talks, but it can only book what the server allows: a really open time, inside the service area, and never for a message that mentions a gas leak or carbon monoxide.

_Portfolio demo. Summit Air HVAC is not a real company. Every name, quote and booking is test data._

## Three demos

| Demo | What it does for the business | Walkthrough |
| ---- | ----------------------------- | ----------- |
| [**Phone receptionist**](docs/voice-receptionist.md) | Answers a real phone number, books the visit during the call, reschedules or cancels it on a later call, tells a returning caller who they are and what they are booked for, and shows it on a live calendar | Call it: [demo page](https://davidbykox.github.io/summit-air-ai-agents/), or watch the [video](https://www.loom.com/share/3b70c0784ce349bf85be0877399a48f2) |
| [Lead booking](docs/demo1-lead-booking.md) | Answers new form, chat and email leads and books the visit | [3-minute video](https://www.loom.com/share/7ee3fc577d794aa989518c9c05745dc5) |
| [Revenue reactivation](docs/demo2-reactivation.md) | Answers replies to old quotes and past customers and books them | [Video](https://www.loom.com/share/ca7e2a9d1ec64a2cac841242ffa83f64) |

All three are built and tested.

**Also runs in n8n:** the lead and reactivation agents can run in n8n too. In a live test on Dec 7, 2026, 6 of 6 scripted conversations passed. [The n8n edition](docs/n8n-edition.md).

## The phone receptionist in 30 seconds

1. You call the number on the [demo page](https://davidbykox.github.io/summit-air-ai-agents/).
2. The AI asks what is wrong, then your street and ZIP code.
3. It offers times that are free in Jobber, and you pick one.
4. It books the visit and reads back the day, time and address.
5. A few seconds later the visit shows on the page's calendar. The calendar shows the kind of visit and the time, never a name, phone number or address.
6. **Need a different time?** Call back from the same phone and ask to reschedule. The AI finds new free times and moves your visit, and the calendar block jumps to the new time. You can also cancel it, or ask "who am I?" on a later call.

![The dispatch board with a booked emergency repair](docs/images/voice-page-board.jpg)

**What you would need:** Jobber, and a voice platform for the phone line (this demo uses Retell AI). The lead and reactivation demos use GoHighLevel instead, by website form, website chat and email.
The phone line sends no texts or emails and can reschedule or cancel a visit you booked, and tell you who you are, from the same phone number. The pictures marked "Illustration" are drawings; [real screenshots are here](docs/ghl-setup.md).

I package the GHL side as a snapshot: [snapshot test](docs/snapshot.md).

## Why it is safe

**The AI decides what to say. The server decides what is allowed.**

- Messages and calls that mention a gas smell or carbon monoxide are not booked. The customer is told to leave the house and call the gas
  company or 911; for form and email messages, staff are alerted too. The phone line sends no alert.
- Only times really open in Jobber can be booked, inside working hours, with the right length.
- Asking twice never books twice, and a returning customer is not added again.
- The AI cannot change a price in Jobber. Its instructions forbid discounts and new prices, and test
  runs fail if it states any other figure.
- The phone number has limits: calls end after 5 minutes, and one number gets 3 calls a day.
- Old quotes are followed up a few people a day (5 in this demo), starting in daytime only.
- Staff can step in: when a person replies, the AI stops. Billing, complaints and unclear messages
  go to a person.

[Every rule, where it lives and the test that proves it](docs/guardrails.md).

## Read further

| Page | What is there |
| ---- | ------------- |
| [Phone receptionist](docs/voice-receptionist.md) | How a call goes, the board, and the limits on a public number |
| [How it works](docs/how-it-works.md) | The whole path on one diagram |
| [n8n edition](docs/n8n-edition.md) | The same agents in n8n, with workflows to import |
| [Real conversations](docs/conversations.md) | What the AI actually wrote |
| [Guardrails](docs/guardrails.md) | The rules and their tests |
| [GoHighLevel setup](docs/ghl-setup.md) | Agents, workflows and pipeline, with screenshots |
| [Snapshot test](docs/snapshot.md) | The setup copied to another sub-account and booking there |
| [Connector and tools](docs/connector-and-tools.md) | What the AI is able to do |
| [Prompts](docs/prompts.md) | What the agents are told, and why |
| [APIs](docs/apis.md) | The Jobber and GoHighLevel calls |
| [Testing](docs/testing.md) | What is tested and how |
| [Decisions](docs/decisions.md) | Trade-offs, and what a real client would change |

## For developers

Python 3.12, an [MCP](https://modelcontextprotocol.io/) server over HTTP, Jobber's GraphQL API,
GoHighLevel's AI agents and workflows, SQLite. 842 unit tests, none of which touch the network.

```bash
uv sync --locked
make test
```

You need [uv](https://docs.astral.sh/uv/) and `make`. Running the server needs your own Jobber
developer app and GoHighLevel account: see [`.env.example`](.env.example). The Jobber user IDs in
[`settings.yaml`](settings.yaml) are placeholders.

All rights reserved: see [LICENSE](LICENSE).
