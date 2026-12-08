# Summit Air HVAC: AI agents that book into Jobber

[![CI](https://github.com/davidbykox/summit-air-ai-agents/actions/workflows/ci.yml/badge.svg)](https://github.com/davidbykox/summit-air-ai-agents/actions/workflows/ci.yml)

An HVAC (heating and cooling) company loses work in two places: new leads nobody answers in
time, and old quotes nobody follows up. These AI assistants answer both and put the visit
straight on the company's calendar in Jobber, its job software. The AI writes the messages, but
it can only book what the server allows: a really open time, inside the service area, and never
for a message that mentions a gas leak or carbon monoxide.

_Portfolio demo. Summit Air HVAC is not a real company. Every name, quote and booking is test data._

![Illustration: a late-night chat lead on the left, the booked repair visit on the right](docs/images/illustration-lead-booking.png)

## Two demos

| Demo | What it does for the business | Walkthrough |
| ---- | ----------------------------- | ----------- |
| [Lead booking](docs/demo1-lead-booking.md) | Answers new form, chat and email leads and books the visit | [3-minute video](https://www.loom.com/share/7ee3fc577d794aa989518c9c05745dc5) |
| [Revenue reactivation](docs/demo2-reactivation.md) | Answers replies to old quotes and past customers and books them | [Video](https://www.loom.com/share/ca7e2a9d1ec64a2cac841242ffa83f64) |

Both demos passed and are complete.

## Also runs in n8n

The same two agents can run in n8n. In a live test
on Dec 7, 2026, 6 of 6 scripted conversations passed. [The n8n edition](docs/n8n-edition.md).

**What you would need:** Jobber and GoHighLevel. It works by website form, website chat and email.
It does not answer phone calls or send texts, and it does not move or cancel visits. The pictures
marked "Illustration" are drawings; [real screenshots are here](docs/ghl-setup.md).

I package the GHL side as a snapshot: [snapshot test](docs/snapshot.md).

## Why it is safe

**The AI decides what to say. The server decides what is allowed.**

- Messages that mention a gas smell or carbon monoxide are not booked. The customer is told to leave the house and call the gas
  company or 911; for form and email messages, staff are alerted too.
- Only times really open in Jobber can be booked, inside working hours, with the right length.
- Asking twice never books twice, and a returning customer is not added again.
- The AI cannot change a price in Jobber. Its instructions forbid discounts and new prices, and test
  runs fail if it states any other figure.
- Old quotes are followed up a few people a day (5 in this demo), starting in daytime only.
- Staff can step in: when a person replies, the AI stops. Billing, complaints and unclear messages
  go to a person.

[Every rule, where it lives and the test that proves it](docs/guardrails.md).

## Read further

| Page | What is there |
| ---- | ------------- |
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
GoHighLevel's AI agents and workflows, SQLite. 741 unit tests, none of which touch the network.

```bash
uv sync --locked
make test
```

You need [uv](https://docs.astral.sh/uv/) and `make`. Running the server needs your own Jobber
developer app and GoHighLevel account: see [`.env.example`](.env.example). The Jobber user IDs in
[`settings.yaml`](settings.yaml) are placeholders.

All rights reserved: see [LICENSE](LICENSE).
