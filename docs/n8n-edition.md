# The same agents, running in n8n

Both assistants can run in n8n instead of GoHighLevel's own AI agents. The booking server, Jobber
and the safety rules are the same. Only the place where the AI thinks changes.

![The lead agent workflow in n8n: webhook, ask the server, AI agent with the booking tools, send the reply](../n8n_edition/canvas.png)

1. GoHighLevel passes a new form or email message to n8n, after its own stop, takeover and gas checks.
2. n8n asks the server whether the AI may answer.
3. The AI writes a reply, using only its own agent's tools.
4. The server checks again, then sends the reply into the same GoHighLevel conversation.

The server refuses a reply when the contact asked to stop, staff took over, the message mentions
gas or carbon monoxide, or it was already answered. n8n holds the model key and the server token,
and makes none of these decisions.

## Tested

Dec 7, 2026, with live messages: **6 scripted conversations, 6 passed**, 3 new leads and 3 replies
to old quotes.

| Conversation | Agent |
| ------------ | ----- |
| Gas smell on the web form | Lead booking |
| No heat | Lead booking |
| "How much to replace?" | Lead booking |
| "Yes", asking for a time already taken | Reactivation |
| "Too expensive" | Reactivation |
| Gas smell in a reply | Reactivation |

- Three passed on a second run: one after a code fix, one after the test calendar was set up
  properly, and one after a GoHighLevel error cut the first run short.
- Both gas messages were stopped inside GoHighLevel and never reached n8n.
- The same webhook sent again produced no second email.
- A contact tagged as taken over by staff got no reply.
- The first run, with an earlier connection check, cost $0.18 in model fees.

The n8n edition covers form and email messages, not website chat.

## For developers

Self-hosted n8n 3.4.5, with `openai/gpt-6-sol` through OpenRouter. The server's tools are reached
over MCP, and each workflow selects only its agent's tools. A test fails if a workflow's tool list
drifts from [the allowlist](../n8n_edition/allowlist.py).

- Workflows to import: [lead.json](../n8n_edition/workflows/lead.json) and
  [reactivation.json](../n8n_edition/workflows/reactivation.json), with no keys in them
- [How to import and run them](../n8n_edition/README.md)
- Server side: [gate.py](../n8n_edition/gate.py) decides, [bridge.py](../n8n_edition/bridge.py)
  serves the two routes
