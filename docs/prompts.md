# Prompts

Each assistant gets written instructions: who it is, what it may say, and what to do in each
situation. They are generated from the company's settings file, so the prices and hours in the
instructions are the same ones the server uses.

## For developers

| File | Used by |
| ---- | ------- |
| [`prompt/_rules.md.j2`](../prompt/_rules.md.j2) | Rules both prompts share |
| [`prompt/system.md.j2`](../prompt/system.md.j2) | Lead booking agents |
| [`prompt/reactivation.md.j2`](../prompt/reactivation.md.j2) | Reactivation agent |

`make prompt` prints the lead agent's instructions, ready to paste into GHL.

### Why they are written this way

- **"Your final answer is sent to the customer word for word."** Without it, a model narrates its
  work and the customer receives lines such as "no stage change is needed".
- **"Offer only times returned by find_open_times."** The server would refuse an invented time
  anyway; the prompt keeps the conversation from promising one.
- **Look the time up again when the customer picks it.** A slot ID expires and is not remembered
  between messages.
- **One result code, one action.** `SLOT_TAKEN`, `SAFETY_BLOCK`, `QUOTE_CLOSED` and the rest each
  have a written response, so a failure never ends in a guess.
- **An explicit `NO_REPLY`.** Silence has to be something the model can say, for hand-offs.
- **Times in one sentence, never a list.** Email dropped the line breaks.
- **A shared rules file.** The gas rule and the "only say booked when it is booked" rule cannot
  drift apart between the two agents.

The prompt is guidance. What must never happen is also in [code](guardrails.md).
