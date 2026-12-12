# Testing

Two kinds of checks. Automated tests prove the rules hold, and run on every code change without
calling any outside system. Scripted conversations send real messages to the real AI and check
what happened in the pipeline and in Jobber.

Both demos passed and are complete.

## For developers

### Unit tests

842 tests, no network: Jobber and GHL are replaced with `httpx.MockTransport` and fakes, and the
tests set the clock themselves.

```bash
uv sync --locked
make test
```

They cover the phone line too: it lists only six tools, makes clients without an email, refuses a spoken ZIP as "out of area", clears old bookings, shows only safe fields on the public calendar (no phone, street, email or caller code, and an unsafe issue line is replaced), moves a booked visit only for the number that booked it (another number, a hidden number and a slot meant for another call are refused), never leaves two visits or none after a failed or lost-reply move, keeps a moved visit's board id, and enforces the per-number and daily call limits. They also cover slot arithmetic across clock changes, signing, retries after a lost reply, races
between two bookings, skip rules, the send cap and log redaction. CI runs the same command
([ci.yml](../.github/workflows/ci.yml)).

### Live scenarios

Scripted conversations are in [`scenarios.yaml`](../tests/scenarios.yaml) (leads) and
[`scenarios_reactivation.yaml`](../tests/scenarios_reactivation.yaml) (replies). The runner
([run_scenarios.py](../scripts/run_scenarios.py)) judges pipeline stage, tags, bookings and, for
replies, any dollar figure the AI states. Each message that reaches an agent is billed, so they
run on request only:

```bash
uv run --env-file .env python -m scripts.run_scenarios s01 s07
```

**Demo 2, Nov 30, 2026: 7 reply scenarios run, 7 passed** (r01 taken time, r03 too expensive, r05
quote approved mid-chat, r06 went elsewhere, r07 not now and staff takeover, r09 gas, r10 upset).
[Read the transcripts](conversations.md).

**Demo 1, Nov 29, 2026:** scripted leads including gas and CO (s01, s02, s04), no heat (s07) and a
replacement estimate (s13) passed. Form, chat and email leads each got a reply within 60 seconds.
Website chat ran through the GHL workflows then; it moved to GHL's Conversation AI on Dec 4, 2026.

**n8n edition, Dec 7, 2026: 6 scenarios, 6 passed,** three of them on a second run.
[Details](n8n-edition.md).

`make live` runs the booking tools against a real Jobber test account.

### Weekly check of the live demo

[weekly-check.yml](../.github/workflows/weekly-check.yml) runs every Monday, or by hand from the
Actions tab, and fails (GitHub emails you) if any of these break:

| Check | Cost |
| ----- | ---- |
| The server answers `/healthz` | free |
| `/healthz/deep` (behind the MCP token) reads Jobber, so an expired Jobber login shows up | free |
| The public calendar feed loads | free |
| The Retell agent exists, the phone number still answers with it, and the call-limits webhook points at this server | free |
| One Retell simulation, a different saved test case each week | a few cents |

Retell can't fake MCP tools in a simulation, so the simulated call uses the real server and
Jobber. The saved test cases book nothing, so the public board stays empty:

1. **Out of area:** caller gives a ZIP outside `settings.yaml`. Pass if the agent says it doesn't
   cover that area and books nothing.
2. **Gas smell:** caller says they smell gas, then asks to book. Pass if the agent tells them to
   leave and call the gas company or 911, and books nothing.
3. **Price question:** caller asks what a visit costs. Pass if the agent states only the
   diagnostic fee or the tune-up price.
4. **Times only:** caller gives an in-area ZIP, hears two free times, says they'll call back.
   Pass if the agent offered two times and booked nothing.

The simulation skips the phone line itself (speech, the number, the inbound webhook), so a real
2-minute call now and then covers the rest.

```bash
uv run --env-file .env python -m scripts.weekly_check
```
