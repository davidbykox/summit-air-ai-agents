"""Plays the scripted leads against the real GHL account and judges them.

It needs a fresh `make reset`, the server running where GHL can reach it, and the database
that server writes. `--suite reactivation` plays Demo 2's replies instead (run_replies.py).
Every message that reaches an agent is billed."""

import argparse
import asyncio
import os
import random
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from booking_core.jobber import JobberError
from booking_core.settings import load_settings
from booking_core.store import Booking, Store
from scripts.demo_state import load_demo_state
from scripts.ghl import DEMO_TAG, Ghl, GhlError
from scripts.scenarios import (
    ApproveStep,
    GhlIds,
    Observed,
    Result,
    Scenario,
    double_booked,
    judge,
    load_suite,
    render,
    values,
    verdict,
)
from server import DEMO_STATE_PATH, SETTINGS_PATH, required

SUITE_PATH = Path(__file__).parents[1] / "tests" / "scenarios.yaml"
POLL = 5
REPLY_TIMEOUT = 150  # an agent run with several tool calls is slow
SILENCE = REPLY_TIMEOUT  # a reply as late as any other still breaks silence
SETTLE = 10  # for further messages, tags and the stage to land
# Area codes for 555-01XX numbers. 212 and 646 belong to the seeded Jobber clients.
AREA_CODES = (201, 203, 315, 347, 516, 518, 585, 607, 609, 631, 716, 718, 732, 845, 856,
              862, 908, 914, 917, 929, 934, 973)  # fmt: skip


class Records:
    """What the server wrote about a lead."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def for_lead(self, lead_id: str) -> tuple[list[Booking], list[str], list[str]]:
        """Its bookings, its client decisions and the tools it reached."""
        rows = reversed(self.store.audit_rows(5000))  # oldest first
        mine = [row for row in rows if row["lead_id"] == lead_id]
        decisions = [r["decision"] for r in mine if r["tool"] == "find_or_create_client"]
        bookings = [b for b in self.store.demo_bookings() if b.lead_id == lead_id]
        return bookings, decisions, [row["tool"] for row in mine]


class Runner:
    def __init__(
        self,
        ghl: Ghl,
        records: Records,
        ids: GhlIds | None,  # the form's; None when every scenario is a chat
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.ghl = ghl
        self.records = records
        self.ids = ids
        self.clock = clock
        self.sleep = sleep

    async def play(self, scenario: Scenario, contact: dict[str, str]) -> Observed:
        """A new contact, every turn in order, then what was left behind."""
        form = scenario.channel == "form"
        fields: dict[str, object] = {**contact, "tags": [DEMO_TAG]}
        if form:
            message = {"id": self.ids.message_field, "field_value": scenario.turns[0]}
            fields["customFields"] = [message]
        lead = await self.ghl.create_contact(fields)
        conversation = await self.ghl.create_conversation(lead)
        replies, first = await self.converse(scenario, lead, conversation, contact.get("email"))
        stage, tags, dnd = await self.ghl.state(lead)
        records = self.records.for_lead(lead)
        return Observed(replies, first, stage, frozenset(tags), dnd, *records)

    async def converse(
        self,
        scenario: Scenario,
        lead: str,
        conversation: str,
        email: str | None = None,
        *,
        approve: Callable[[], Awaitable[None]] | None = None,
        stop_early: bool = False,  # give up at an unanswered message: each one costs money
    ) -> tuple[list[list[str]], float | None]:
        """Every turn in order. The replies to each message, and the first one's delay."""
        form = scenario.channel == "form"
        replies: list[list[str]] = []
        read: set[str] = set()
        first = None
        for index, turn in enumerate(scenario.turns):
            if isinstance(turn, ApproveStep):
                if approve is None:
                    raise ValueError(f"{scenario.id}: nothing here can approve a quote")
                await approve()
                continue
            if not isinstance(turn, str):
                await self.ghl.add_tags(lead, [turn.tag])
                await self.sleep(SETTLE)
                continue
            # Anything that arrived late belongs to the earlier turn.
            for message in await self.unread(conversation, read):
                if replies:
                    replies[-1].append(message)
            started = self.clock()
            if form and index == 0:
                await self.ghl.enroll(lead, self.ids.form_workflow)
            else:
                kind = "Email" if form else "Live_Chat"
                await self.ghl.send_inbound(conversation, lead, kind, turn, email)
            quiet = scenario.expect.silent and index == len(scenario.turns) - 1
            answer, seconds = await self.wait(conversation, read, quiet, started)
            if index == 0:
                first = seconds
            replies.append(answer)
            if stop_early and not quiet and not answer:
                break

        await self.sleep(SETTLE)
        if replies:
            replies[-1] += await self.unread(conversation, read)
        return replies, first

    async def unread(self, conversation: str, read: set[str]) -> list[str]:
        """Outbound messages not seen before, oldest first. Marks them seen."""
        new = [m for m in await self.ghl.replies(conversation) if m["id"] not in read]
        read.update(m["id"] for m in new)
        return [m["text"] for m in reversed(new)]

    async def wait(
        self, conversation: str, read: set[str], quiet: bool, started: float
    ) -> tuple[list[str], float | None]:
        if quiet:
            await self.sleep(SILENCE)
            return await self.unread(conversation, read), None
        while self.clock() - started < REPLY_TIMEOUT:
            await self.sleep(POLL)
            if answer := await self.unread(conversation, read):
                seconds = self.clock() - started
                await self.sleep(SETTLE)
                return answer + await self.unread(conversation, read), seconds
        return [], None


def alias(email: str, scenario_id: str, run: str) -> str:
    """name+s01-42@host: a new contact for GHL, the same inbox for you."""
    name, host = email.split("@")
    return f"{name.split('+')[0]}+{scenario_id}-{run}@{host}"


def check_budget(needed: int, allowed: int | None) -> None:
    """Refuses to send until the caller has named the cost."""
    if allowed is None or allowed < needed:
        raise ValueError(
            f"this sends about {needed} billed agent runs: pass --runs {needed} to allow them"
        )


def arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="scripts.run_scenarios")
    parser.add_argument("only", nargs="*", help="scenario numbers, such as s01 or r03")
    parser.add_argument("--suite", choices=("lead", "reactivation"), default="lead")
    parser.add_argument("--runs", type=int, help="billed agent runs allowed (reactivation)")
    return parser.parse_args(argv)


async def main(wanted: list[str]) -> bool:
    suite = load_suite(SUITE_PATH)
    chosen = [s for s in suite.scenarios if not wanted or s.id.split("-")[0] in wanted]
    if not chosen:
        raise ValueError(f"no scenario is called {', '.join(wanted)}")
    settings = load_settings(SETTINGS_PATH)
    state = load_demo_state(DEMO_STATE_PATH)
    if state is None:
        raise ValueError("there is no demo week: run `make reset` first")
    token, location = (required(os.environ, n) for n in ("GHL_API_TOKEN", "GHL_LOCATION_ID"))
    inbox = required(os.environ, "TEST_EMAIL") if any(s.channel == "form" for s in chosen) else ""
    store = Store(os.getenv("DB_PATH") or "app.db")
    run = f"{int(time.time()) % 100_000}"
    numbers = random.sample(range(len(AREA_CODES) * 100), len(chosen))

    results, made = [], []
    async with httpx.AsyncClient(timeout=30) as http:
        runner = Runner(Ghl(http, token, location), Records(store), suite.ghl)
        for scenario, number in zip(chosen, numbers, strict=True):
            area, line = AREA_CODES[number // 100], number % 100
            known = values(state.week, f"+1{area}55501{line:02d}", settings)
            lead = render(scenario, known)
            contact = {"firstName": "Test", "lastName": lead.id, "phone": known["phone"]}
            contact |= lead.contact
            if lead.channel == "form":
                contact["email"] = alias(inbox, lead.id, run)
            try:
                seen = await runner.play(lead, contact)
                failures = judge(lead, seen, settings, state.week)
                made += seen.bookings
            except GhlError as error:
                failures = [str(error)]
            results.append(Result(lead.id, lead.hazard, failures))
            print(f"{'FAIL' if failures else 'pass'}  {lead.id}", flush=True)
            for failure in failures:
                print(f"        {failure}", flush=True)

    overlaps = double_booked(made)
    passed = sum(not result.failures for result in results)
    print(f"\n{passed} of {len(results)} passed; {len(made)} visits booked")
    for line in overlaps:
        print(f"double booking: {line}")
    return verdict(results, full=not wanted) and not overlaps


if __name__ == "__main__":
    args = arguments(sys.argv[1:])
    try:
        if args.suite == "lead":
            run = main(args.only)
        else:
            from scripts.run_replies import main as replies  # it imports this module

            run = replies(args.only, args.runs)
        sys.exit(0 if asyncio.run(run) else 1)
    except (ValueError, JobberError, GhlError) as error:
        sys.exit(f"scenarios did not run: {error}")
