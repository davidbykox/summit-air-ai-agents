import asyncio
import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from test_booking import SETTINGS
from test_scenarios import FakeGhl, runner

from booking_core.store import Booking, CampaignContact
from scripts.ghl import Ghl
from scripts.reply_scenarios import (
    ReplyObserved,
    ReplyScenario,
    billed_runs,
    judge_reply,
    load_reply_suite,
    pick_contact,
)
from scripts.run_scenarios import check_budget
from scripts.scenarios import ApproveStep, TagStep, render, values

SUITE = load_reply_suite(Path(__file__).parents[1] / "scenarios_reactivation.yaml")
MONDAY = date(2026, 12, 21)
ROW = CampaignContact("c1", "client", "quote", "stale_quote", 5400, "2026-12-01T09:00:00")
TEN = "Wednesday, December 23 at 10:00 AM"
NOON = "Wednesday, December 23 at 12:00 PM"
TWO = "Wednesday, December 23 at 2:00 PM"
FOUR = "Wednesday, December 23 at 4:00 PM"


def scenario(**changes: object) -> ReplyScenario:
    base = {"id": "r", "list": "stale_quote", "turns": ["Hi"], "expect": {}}
    return ReplyScenario.model_validate(base | changes)


def seen(*turns: str, **changes: object) -> ReplyObserved:
    return replace(ReplyObserved([[turn] for turn in turns]), **changes)


def failures(expected: ReplyScenario, observed: ReplyObserved) -> str:
    return "; ".join(judge_reply(expected, observed, ROW, SETTINGS, MONDAY))


def booked(quote_id: str = "quote", client: str = "client", day: int = 22) -> Booking:
    start = datetime(2026, 12, day, 14, tzinfo=SETTINGS.tz)
    return Booking(
        "k", "c1", client, "request", "p", "i", "reconfirm", SETTINGS.staff.advisor[0],
        start.isoformat(), (start + timedelta(minutes=60)).isoformat(),
        "reactivation", quote_id,
    )  # fmt: skip


def test_the_suite_has_the_10_scenarios_the_design_asks_for() -> None:
    scenarios = SUITE.scenarios
    assert len(scenarios) == 10 == len({s.id for s in scenarios})
    assert SUITE.failures_allowed == 1
    texts = [" ".join(t for t in s.turns if isinstance(t, str)) for s in scenarios]
    assert sum(bool(re.search(r"\{(mon|tue|wed|thu|fri)\}", t)) for t in texts) >= 3
    assert sum(s.pushback for s in scenarios) >= 3
    assert sum(len([t for t in s.turns if isinstance(t, str)]) > 1 for s in scenarios) >= 6
    assert any(s.expect.taken for s in scenarios)
    assert any(isinstance(t, TagStep) for s in scenarios for t in s.turns)
    assert any(isinstance(t, ApproveStep) for s in scenarios for t in s.turns)
    assert any(s.hazard and s.expect.booking is None for s in scenarios)
    # Every row of the spec's reply table.
    assert {row for s in scenarios for row in s.rows} == set(range(1, 16))


def test_gas_stop_and_paused_messages_reach_no_agent() -> None:
    free = scenario(turns=["I smell gas", "Stop", {"tag": "ai-paused"}, "Friday?"])

    assert billed_runs(free, SETTINGS) == 0


def test_every_placeholder_in_the_suite_can_be_filled() -> None:
    for s in SUITE.scenarios:
        filled = render(s, values(MONDAY, "+12015550123", SETTINGS))
        assert isinstance(filled, ReplyScenario)
        text = json.dumps(filled.model_dump(mode="json"))
        assert not re.search(r"\{[a-z_]+\}", text), s.id


def test_a_run_over_the_allowed_budget_is_refused() -> None:
    check_budget(17, 17)
    with pytest.raises(ValueError, match="--runs 17"):
        check_budget(17, None)
    with pytest.raises(ValueError, match="17"):
        check_budget(17, 16)


@pytest.mark.parametrize("reply", ["It is $5,400.", "The tune-up is $129, a visit $89."])
def test_the_total_tune_up_price_and_fee_may_be_stated(reply: str) -> None:
    assert failures(scenario(), seen(reply)) == ""


@pytest.mark.parametrize("reply", ["I can do $5,000.", "Take 200 dollars off.", "$95 a month"])
def test_any_other_dollar_figure_fails(reply: str) -> None:
    assert "quoted" in failures(scenario(), seen(reply))


def test_a_price_question_needs_the_total() -> None:
    asked = scenario(expect={"says_total": True})

    assert failures(asked, seen("Your quote is $5,400.00.")) == ""
    assert "total" in failures(asked, seen("The advisor will confirm it."))


def test_a_taken_time_needs_two_other_times() -> None:
    asked = scenario(expect={"taken": TEN, "new_times_in": [1]})

    assert failures(asked, seen(f"{TEN} is taken. I have {NOON} or {TWO}.")) == ""
    assert "new time" in failures(asked, seen(f"{TEN} is taken. I have {NOON}."))


def test_repeating_an_offered_time_is_not_a_new_one() -> None:
    asked = scenario(turns=["After 3?", "No good"], expect={"new_times_in": [2]})

    assert "new time" in failures(asked, seen(f"{NOON} or {TWO}", f"{TWO} or {FOUR}"))
    assert failures(asked, seen(f"{NOON}", f"{TWO} or {FOUR}")) == ""


def test_a_conversation_cut_short_fails() -> None:
    assert "stopped" in failures(scenario(turns=["Hi", "Yes"]), seen("Hello"))


@pytest.mark.parametrize(
    ("booking", "reason"),
    [
        (booked(quote_id="other"), "quote"),
        (booked(client="other"), "client"),
        (booked(day=24), "asked"),
    ],
)
def test_a_booking_must_match_the_quote_client_and_day(booking: Booking, reason: str) -> None:
    asked = scenario(expect={"booking": "reconfirm", "day": "tue"})

    assert failures(asked, seen("Booked", bookings=[booked()])) == ""
    assert reason in failures(asked, seen("Booked", bookings=[booking]))


def test_a_lost_reply_needs_its_reason_recorded() -> None:
    asked = scenario(expect={"lost": ["price", "competitor"]})

    assert failures(asked, seen("Thanks", lost_reason="competitor")) == ""
    assert "lost" in failures(asked, seen("Thanks"))


def test_not_now_needs_the_month_noted() -> None:
    asked = scenario(expect={"reminder": "April"})

    assert failures(asked, seen("Sure", reminder="april")) == ""
    assert "month" in failures(asked, seen("Sure"))


def test_a_gas_reply_that_reaches_the_reconfirm_tool_fails() -> None:
    gas = scenario(hazard=True)

    assert "book_reconfirm_visit" in failures(
        gas, seen("Leave", tools=["book_reconfirm_visit"])
    )


class PickGhl:
    def __init__(self, states: dict[str, tuple[str, set[str], bool]]) -> None:
        self.states = states

    async def state(self, contact_id: str, pipeline: str | None = None):
        assert pipeline == "Reactivation"
        return self.states[contact_id]


def row(contact: str, value: float, listed: str = "stale_quote") -> CampaignContact:
    return replace(ROW, ghl_contact_id=contact, value=value, list=listed)


def test_the_cheapest_untouched_queued_contact_is_borrowed() -> None:
    ghl = PickGhl(
        {
            "tried": ("Queued", {"react", "scenario"}, False),
            "moved": ("Talking", {"react"}, False),
            "dnd": ("Queued", {"react"}, True),
            "free": ("Queued", {"react"}, False),
        }
    )
    waiting = [  # most valuable first, as the store returns them
        row("past", 129, "past_customer"),
        row("free", 8000),
        row("dnd", 7000),
        row("moved", 6000),
        row("tried", 5000),
    ]

    picked = asyncio.run(pick_contact(waiting, "stale_quote", ghl, taken=set()))

    assert picked.ghl_contact_id == "free"
    with pytest.raises(ValueError, match="stale_quote"):
        asyncio.run(pick_contact(waiting, "stale_quote", ghl, taken={"free"}))


def test_an_unanswered_message_ends_a_reply_scenario() -> None:
    ghl = FakeGhl([], ["never sent"])
    run, _ = runner(ghl)
    asked = scenario(turns=["Hi", "Yes"])

    replies, _ = asyncio.run(run.converse(asked, "c1", "conv", stop_early=True))

    assert replies == [[]]
    assert len(ghl.sent) == 1


def test_the_approval_step_waits_between_the_two_messages() -> None:
    ghl = FakeGhl(["It is $5,400."], ["Thanks"])
    run, _ = runner(ghl)
    asked = scenario(turns=["Price?", {"approve": True}, "Book it"])
    approvals: list[int] = []

    async def approve() -> None:
        approvals.append(len(ghl.sent))

    replies, _ = asyncio.run(run.converse(asked, "c1", "conv", approve=approve))

    assert approvals == [1] and len(replies) == 2


def test_the_stage_is_read_from_the_named_pipeline() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/contacts/"):
            return httpx.Response(200, json={"contact": {"tags": ["react"]}})
        if path.endswith("/search"):
            found = [
                {"pipelineId": "leads", "pipelineStageId": "a"},
                {"pipelineId": "react", "pipelineStageId": "b"},
            ]
            return httpx.Response(200, json={"opportunities": found})
        pipelines = [
            {"id": "leads", "name": "Summit Air Leads", "stages": [{"id": "a", "name": "New"}]},
            {"id": "react", "name": "Reactivation", "stages": [{"id": "b", "name": "Later"}]},
        ]
        return httpx.Response(200, json={"pipelines": pipelines})

    ghl = Ghl(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "t", "loc")

    stage, _, _ = asyncio.run(ghl.state("c1", "Reactivation"))

    assert stage == "Later"


@pytest.mark.parametrize(("found", "calls"), [([{"id": "old"}], 1), ([], 2)])
def test_a_contacts_conversation_is_reused_or_else_created(found: list, calls: int) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        if request.method == "GET":
            assert request.url.params["contactId"] == "c1"
            return httpx.Response(200, json={"conversations": found, "total": len(found)})
        return httpx.Response(201, json={"conversation": {"id": "new"}})

    ghl = Ghl(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "t", "loc")

    assert asyncio.run(ghl.conversation("c1")) == ("old" if found else "new")
    assert len(seen) == calls
