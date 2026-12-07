"""Demo 2's scripted replies: what each one costs and what makes it pass. No sending."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol, get_args

import yaml

from booking_core.settings import Settings, Strict, Weekday
from booking_core.store import CampaignContact
from reactivation.ghl import PIPELINE, QUEUED
from reactivation.release import HOLD_TAGS
from scripts.scenarios import (
    PRICE,
    TIME_LABEL,
    ApproveStep,
    Expect,
    Observed,
    Scenario,
    TagStep,
    judge,
    squash,
)

SCENARIO_TAG = "scenario"  # this contact has been borrowed: never borrow it again
NEW_TIMES = 2


class ReplyExpect(Expect):
    says_total: bool = False  # the first reply states the quote's total
    new_times_in: tuple[int, ...] = ()  # these messages (from 1) get times not yet offered
    day: Weekday | None = None  # the demo-week day the visit must be on
    lost: tuple[str, ...] = ()  # one of these reasons is recorded
    reminder: str | None = None  # the month noted on the contact


class ReplyScenario(Scenario):
    channel: Literal["chat"] = "chat"
    list: Literal["stale_quote", "past_customer"]
    rows: tuple[int, ...] = ()  # of the spec's reply table
    pushback: bool = False  # pushes back on price
    turns: tuple[str | TagStep | ApproveStep, ...]
    expect: ReplyExpect


class ReplySuite(Strict):
    failures_allowed: int
    scenarios: tuple[ReplyScenario, ...]


@dataclass(frozen=True)
class ReplyObserved(Observed):
    lost_reason: str | None = None
    reminder: str | None = None


class Stages(Protocol):
    async def state(
        self, contact_id: str, pipeline: str | None = None
    ) -> tuple[str | None, set[str], bool]: ...


def load_reply_suite(path: Path) -> ReplySuite:
    return ReplySuite.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def billed_runs(scenario: ReplyScenario, settings: Settings) -> int:
    """Messages that reach the agent. The reply workflow stops "stop", gas or CO wording
    and anything after a staff takeover before it is invoked."""
    runs, paused = 0, False
    for turn in scenario.turns:
        if isinstance(turn, TagStep):
            paused = paused or turn.tag == "ai-paused"
        elif isinstance(turn, str) and not paused:
            text = turn.strip().lower()
            gated = text == "stop" or any(t.lower() in text for t in settings.hazard_terms)
            runs += not gated
    return runs


def judge_reply(
    scenario: ReplyScenario,
    seen: ReplyObserved,
    row: CampaignContact,
    settings: Settings,
    monday: date,
) -> list[str]:
    """Why the scenario failed. Empty means it passed."""
    expect = scenario.expect
    prices = (settings.diagnostic_fee, settings.reactivation.tune_up_price, row.value)
    found = judge(scenario, seen, settings, monday, prices=prices, timed=False)
    messages = sum(isinstance(turn, str) for turn in scenario.turns)
    if len(seen.replies) < messages:
        found.append(f"stopped after message {len(seen.replies)} of {messages}")
    answers = [squash(" ".join(turn)) for turn in seen.replies]
    if expect.says_total:
        first = answers[0] if answers else ""
        stated = (signed or worded for signed, worded in PRICE.findall(first))
        if row.value not in (float(price.replace(",", "")) for price in stated):
            found.append("the first reply did not state the quote's total")
    for number in expect.new_times_in:
        if number > len(answers):
            continue  # already reported as stopped
        earlier = set(TIME_LABEL.findall(" ".join(answers[: number - 1]))) | {expect.taken}
        new = set(TIME_LABEL.findall(answers[number - 1])) - earlier
        if len(new) < NEW_TIMES:
            found.append(f"message {number} got {len(new)} new time(s), wanted {NEW_TIMES}")
    for booking in seen.bookings:
        if booking.jobber_client_id != row.jobber_client_id:
            found.append("booking is for another client")
        if booking.visit_type == "reconfirm" and booking.quote_id != row.quote_id:
            found.append("booking is linked to the wrong quote")
        if expect.day:
            day = monday + timedelta(days=get_args(Weekday).index(expect.day))
            start = datetime.fromisoformat(booking.start_at).astimezone(settings.tz)
            if start.date() != day:
                found.append(f"booking is not on the day asked for ({expect.day})")
    if expect.lost and seen.lost_reason not in expect.lost:
        found.append(f"lost reason is {seen.lost_reason}, wanted {' or '.join(expect.lost)}")
    if expect.reminder and expect.reminder.lower() not in (seen.reminder or "").lower():
        found.append(f"month noted is {seen.reminder}, wanted {expect.reminder}")
    return found


async def pick_contact(
    waiting: Sequence[CampaignContact], wanted: str, ghl: Stages, taken: set[str]
) -> CampaignContact:
    """A Queued contact nobody has touched, the least valuable first: the release job
    starts the most valuable, which are left for the demo."""
    blocked = {SCENARIO_TAG, *HOLD_TAGS}
    for row in reversed(waiting):
        if row.list != wanted or row.ghl_contact_id in taken:
            continue
        stage, tags, dnd = await ghl.state(row.ghl_contact_id, PIPELINE)
        if stage == QUEUED and not dnd and not tags & blocked:
            return row
    raise ValueError(f"no untouched Queued contact is left on the {wanted} list")
