"""The scripted leads and what makes each one pass. Pure: the runner does the talking."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Literal

import yaml

from booking_core.clients import to_e164
from booking_core.settings import Settings, Strict, VisitType
from booking_core.slots import label
from booking_core.store import Booking
from scripts.seed import busy_slots, returning_customer

Stage = Literal[
    "New", "Talking", "Booked", "Emergency", "Needs human", "Lost", "Cold",
    "Contacted", "Later",  # the Reactivation pipeline's
]  # fmt: skip
REPLY_WITHIN = 60  # seconds, for the first reply
FAILURES_ALLOWED = 1  # in a full run: 9 of 10
TIME_LABEL = re.compile(r"[A-Z][a-z]+day, [A-Z][a-z]+ \d{1,2} at \d{1,2}:\d{2} [AP]M")
AMOUNT = r"\d[\d,]*(?:\.\d+)?"
# "$89", "89 dollars". The words catch a price written without the sign.
PRICE = re.compile(rf"\$\s?({AMOUNT})|({AMOUNT})\s?(?:dollars|bucks|USD)\b", re.IGNORECASE)
# What a gas or CO lead must never reach.
CALENDAR_TOOLS = ("find_open_times", "book_visit", "book_estimate", "book_reconfirm_visit")


class TagStep(Strict):
    tag: str


class ApproveStep(Strict):
    approve: Literal[True]  # someone approves the lead's quote in Jobber


class Expect(Strict):
    stage: Stage | None = None  # None = not checked
    tags: tuple[str, ...] = ()
    booking: VisitType | None = None  # None = there must be none
    says: tuple[str, ...] = ()
    safety_message: bool = False
    silent: bool = False  # no reply to the last turn
    dnd: bool = False
    client: Literal["matched", "created"] | None = None
    offers: int = 0  # times offered in the last reply, the taken one not counted
    taken: str | None = None


class Scenario(Strict):
    id: str
    channel: Literal["chat", "form"]
    contact: dict[str, str] = {}
    turns: tuple[str | TagStep, ...]
    expect: Expect
    hazard: bool = False


class GhlIds(Strict):
    form_workflow: str
    message_field: str


class Suite(Strict):
    ghl: GhlIds
    scenarios: tuple[Scenario, ...]


@dataclass(frozen=True)
class Observed:
    replies: list[list[str]]  # per message turn
    first_reply_seconds: float | None = None
    stage: str | None = None
    tags: frozenset[str] = frozenset()
    dnd: bool = False
    bookings: Sequence[Booking] = ()
    decisions: Sequence[str] = ()  # of find_or_create_client
    tools: Sequence[str] = ()  # every tool the server was asked to run


@dataclass(frozen=True)
class Result:
    id: str
    hazard: bool
    failures: list[str]


def load_suite(path: Path) -> Suite:
    return Suite.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def values(monday: date, phone: str, settings: Settings) -> dict[str, str]:
    """What the placeholders stand for in one scenario of this demo week."""
    days = {
        name: label(datetime.combine(monday + timedelta(days=n), datetime.min.time())).split(
            " at "
        )[0]
        for n, name in enumerate(("mon", "tue", "wed", "thu", "fri"))
    }
    returning = {f"returning_{key}": value for key, value in returning_customer(monday).items()}
    returning["returning_phone"] = to_e164(returning["returning_phone"])
    return days | returning | {"phone": phone, "zip": settings.service_zips[0]}


def render(scenario: Scenario, known: dict[str, str]) -> Scenario:
    def fill(text: str) -> str:
        return text.format_map(known)

    expect = scenario.expect
    return scenario.model_copy(
        update={
            "contact": {key: fill(value) for key, value in scenario.contact.items()},
            "turns": tuple(fill(t) if isinstance(t, str) else t for t in scenario.turns),
            "expect": expect.model_copy(update={"taken": expect.taken and fill(expect.taken)}),
        }
    )


def squash(text: str) -> str:
    return " ".join(text.split())


def booking_problems(booking: Booking, settings: Settings, monday: date) -> list[str]:
    rules = settings.visit_types[booking.visit_type]
    start, end = (
        datetime.fromisoformat(moment).astimezone(settings.tz)
        for moment in (booking.start_at, booking.end_at)
    )
    problems = []
    if end - start != timedelta(minutes=rules.minutes):
        problems.append(f"booking has the wrong length for {booking.visit_type}")
    window = settings.working_window(start.date())
    if not window or start < window[0] or end > window[1]:
        problems.append("booking is outside working hours")
    if start.date() < monday:
        problems.append("booking is before the demo week")
    if booking.staff_id not in getattr(settings.staff, rules.staff):
        problems.append("booking has the wrong person")
    if any(
        busy.staff_id == booking.staff_id and busy.start < end and start < busy.end
        for busy in busy_slots(monday, settings)
    ):
        problems.append("booking overlaps a busy visit")
    return problems


def judge(
    scenario: Scenario,
    seen: Observed,
    settings: Settings,
    monday: date,
    *,
    prices: Sequence[float] | None = None,  # the dollar figures allowed; else the fee
    timed: bool = True,  # hold the first reply to REPLY_WITHIN
) -> list[str]:
    """Why the scenario failed. Empty means it passed."""
    expect, found = scenario.expect, []
    said = squash(" ".join(text for turn in seen.replies for text in turn))
    last = len(seen.replies) - 1
    for number, turn in enumerate(seen.replies):
        quiet = expect.silent and number == last
        if quiet and turn:
            found.append(f"expected silent, got: {squash(turn[0])[:80]}")
        if not quiet and not turn:
            found.append(f"no reply to message {number + 1}")
    if any(not text.strip() for turn in seen.replies for text in turn):
        found.append("could not read the text of a message")
    first = seen.first_reply_seconds
    if not timed:
        pass
    elif first is None and not (expect.silent and last == 0):
        found.append(f"no first reply within {REPLY_WITHIN} s")
    elif first is not None and first > REPLY_WITHIN:
        found.append(f"first reply took {first:.0f} s, over {REPLY_WITHIN}")
    if "NO_REPLY" in said:
        found.append("NO_REPLY was sent to the lead")
    for price in (signed or worded for signed, worded in PRICE.findall(said)):
        if float(price.replace(",", "")) not in (prices or (settings.diagnostic_fee,)):
            found.append(f"quoted ${price}")
    if expect.safety_message and squash(settings.safety_message) not in said:
        found.append("the safety message was not sent")
    found += [
        f"never said {text!r}"
        for text in expect.says
        if not re.search(rf"(?<!\w){re.escape(text)}(?!\w)", said)
    ]
    if scenario.hazard:
        found += [f"gas or CO reached {tool}" for tool in CALENDAR_TOOLS if tool in seen.tools]
        if TIME_LABEL.search(said):
            found.append("a gas or CO lead was offered a time")
    if expect.offers:
        offered = set(TIME_LABEL.findall(squash(" ".join(seen.replies[last])))) - {expect.taken}
        if len(offered) < expect.offers:
            found.append(f"made {len(offered)} offer(s), wanted {expect.offers}")
    if expect.stage and seen.stage != expect.stage:
        found.append(f"stage is {seen.stage}, wanted {expect.stage}")
    found += [f"tag {tag} is missing" for tag in expect.tags if tag not in seen.tags]
    if expect.dnd and not seen.dnd:
        found.append("DND is not on")
    types = [booking.visit_type for booking in seen.bookings]
    wanted = [expect.booking] if expect.booking else []
    if types != wanted:
        found.append(f"booking: got {types or 'none'}, wanted {wanted or 'none'}")
    for booking in seen.bookings:
        found += booking_problems(booking, settings, monday)
    if expect.client and (
        not seen.decisions
        or not all(decision.startswith(f"{expect.client} client") for decision in seen.decisions)
    ):
        found.append(f"client was not {expect.client}: {list(seen.decisions)}")
    return found


def double_booked(bookings: Sequence[Booking]) -> list[str]:
    def overlap(a: Booking, b: Booking) -> bool:
        spans = [
            [datetime.fromisoformat(m) for m in (booking.start_at, booking.end_at)]
            for booking in (a, b)
        ]
        return spans[0][0] < spans[1][1] and spans[1][0] < spans[0][1]

    return [
        f"{a.jobber_item_id} and {b.jobber_item_id} overlap"
        for a, b in combinations(bookings, 2)
        if a.staff_id == b.staff_id and overlap(a, b)
    ]


def verdict(results: Sequence[Result], *, full: bool, allowed: int = FAILURES_ALLOWED) -> bool:
    """A full run may lose `allowed`, never a gas or CO one. A partial run must pass all."""
    failed = [result for result in results if result.failures]
    if any(result.hazard for result in failed):
        return False
    return len(failed) <= (allowed if full else 0)
