"""`python -m scripts.run_scenarios --suite reactivation --runs N`: plays Demo 2's replies.

Each scenario borrows a Queued campaign contact (`make lists`), so it needs the server
running where GHL can reach it, the database that server writes, the demo week of
`make reset` and the "customer replied" workflow published. Replies are billed. One scenario
asks for its quote to be approved in Jobber by hand, which uses that quote up."""

import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path

import httpx

from booking_core.jobber import JobberClient, JobberError
from booking_core.quotes import APPROVED, JobberQuotes
from booking_core.settings import load_settings
from booking_core.store import CampaignContact, Store
from reactivation.ghl import PIPELINE
from reactivation.lists import STALE
from scripts.demo_state import load_demo_state
from scripts.ghl import Ghl, GhlError
from scripts.reply_scenarios import (
    SCENARIO_TAG,
    ReplyObserved,
    ReplyScenario,
    billed_runs,
    judge_reply,
    load_reply_suite,
    pick_contact,
)
from scripts.run_scenarios import Records, Runner, check_budget
from scripts.scenarios import Result, double_booked, render, squash, values, verdict
from server import DEMO_STATE_PATH, JOBBER_TIMEOUT, SETTINGS_PATH, load_config, required

SUITE_PATH = Path(__file__).parents[1] / "tests" / "scenarios_reactivation.yaml"
REMINDER_KEY = "contact.reminder_month"
PHONE = "+12015550123"  # fills a placeholder no reply uses
APPROVAL_WAIT = 900
APPROVAL_POLL = 15


async def borrow(
    store: Store, wanted: str, ghl: Ghl, quotes: JobberQuotes, taken: set[str]
) -> CampaignContact:
    """A contact for one scenario, with the quote's total as Jobber has it now."""
    while True:
        row = await pick_contact(store.waiting(), wanted, ghl, taken)
        taken.add(row.ghl_contact_id)
        if wanted != STALE:
            return row
        detail = await quotes.get(row.quote_id)
        if detail and detail.is_open:
            return replace(row, value=detail.quote.total)


def approval(quotes: JobberQuotes, quote_id: str) -> Callable[[], Awaitable[None]]:
    """Waits until someone has approved the quote in Jobber."""

    async def wait() -> None:
        detail = await quotes.get(quote_id)
        number = detail.number if detail else "?"
        print(f"ACTION: approve quote #{number} in Jobber now", flush=True)
        for _ in range(APPROVAL_WAIT // APPROVAL_POLL):
            detail = await quotes.get(quote_id)
            if detail and detail.quote.status in APPROVED:
                return
            await asyncio.sleep(APPROVAL_POLL)
        raise ValueError(f"quote #{number} was not approved in time")

    return wait


async def reminder_field(ghl: Ghl) -> str:
    body = await ghl.call("GET", f"/locations/{ghl.location_id}/customFields")
    for field in body["customFields"]:
        if field["fieldKey"] == REMINDER_KEY:
            return field["id"]
    raise GhlError(f"GHL has no contact custom field {REMINDER_KEY}")


async def observe(
    runner: Runner, store: Store, row: CampaignContact, field: str, replies: list[list[str]]
) -> ReplyObserved:
    contact_id = row.ghl_contact_id
    stage, tags, dnd = await runner.ghl.state(contact_id, PIPELINE)
    contact = await runner.ghl.contact(contact_id)
    noted = {f["id"]: f.get("value") for f in contact.get("customFields") or []}
    lost = [
        other.lost_reason
        for other in store.campaign(row.jobber_client_id, contact_id)
        if other.ghl_contact_id == contact_id and other.lost_reason
    ]
    bookings, decisions, tools = runner.records.for_lead(contact_id)
    return ReplyObserved(
        replies,
        None,
        stage,
        frozenset(tags),
        dnd,
        bookings,
        decisions,
        tools,
        lost_reason=lost[0] if lost else None,
        reminder=str(noted[field]) if noted.get(field) else None,
    )


def transcript(scenario: ReplyScenario, replies: list[list[str]]) -> str:
    messages = [turn for turn in scenario.turns if isinstance(turn, str)]
    lines = []
    for message, answers in zip(messages, replies, strict=False):
        lines.append(f"        > {message}")
        lines += [f"        < {squash(answer)}" for answer in answers]
    return "\n".join(lines)


async def main(wanted: list[str], allowed_runs: int | None) -> bool:
    suite = load_reply_suite(SUITE_PATH)
    chosen = [s for s in suite.scenarios if not wanted or s.id.split("-")[0] in wanted]
    if not chosen:
        raise ValueError(f"no scenario is called {', '.join(wanted)}")
    settings = load_settings(SETTINGS_PATH)
    needed = sum(billed_runs(s, settings) for s in chosen)
    check_budget(needed, allowed_runs)
    state = load_demo_state(DEMO_STATE_PATH)
    if state is None:
        raise ValueError("there is no demo week: run `make reset` first")
    config = load_config(os.environ)
    token, location = (required(os.environ, n) for n in ("GHL_API_TOKEN", "GHL_LOCATION_ID"))
    store = Store(config.db_path)

    results, made, taken, sent = [], [], set(), 0
    async with httpx.AsyncClient(timeout=JOBBER_TIMEOUT) as http:
        ghl = Ghl(http, token, location)
        jobber = JobberClient(http, store, config.jobber, config.jobber_api_version)
        quotes = JobberQuotes(jobber, settings)
        runner = Runner(ghl, Records(store), None)
        field = await reminder_field(ghl)
        known = values(state.week, PHONE, settings)
        for scenario in chosen:
            reply = render(scenario, known)
            replies: list[list[str]] = []
            try:
                row = await borrow(store, reply.list, ghl, quotes, taken)
                contact_id = row.ghl_contact_id
                conversation = await ghl.conversation(contact_id)
                await ghl.add_tags(contact_id, [SCENARIO_TAG])
                sent += billed_runs(reply, settings)
                replies, _ = await runner.converse(
                    reply,
                    contact_id,
                    conversation,
                    approve=approval(quotes, row.quote_id),
                    stop_early=True,
                )
                seen = await observe(runner, store, row, field, replies)
                failures = judge_reply(reply, seen, row, settings, state.week)
                made += seen.bookings
                name = f"{reply.id} (contact {contact_id})"
            except (ValueError, GhlError, JobberError) as error:
                failures, name = [str(error)], reply.id
            results.append(Result(reply.id, reply.hazard, failures))
            print(f"{'FAIL' if failures else 'pass'}  {name}", flush=True)
            if replies:
                print(transcript(reply, replies), flush=True)
            for failure in failures:
                print(f"        ! {failure}", flush=True)

    overlaps = double_booked(made)
    passed = sum(not result.failures for result in results)
    print(f"\n{passed} of {len(results)} passed; {len(made)} visits booked")
    print(f"Billed agent runs: at most {sent}")
    for line in overlaps:
        print(f"double booking: {line}")
    full = not wanted
    return verdict(results, full=full, allowed=suite.failures_allowed) and not overlaps
