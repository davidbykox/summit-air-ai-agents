import asyncio
import json
import re
from collections import Counter
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError
from test_booking import SETTINGS

from booking_core.store import Booking, Store
from scripts.ghl import Ghl
from scripts.run_scenarios import Records, Runner, alias
from scripts.scenarios import (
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

SUITE = load_suite(Path(__file__).parents[1] / "scenarios.yaml")
MONDAY = date(2026, 12, 14)
GAS = SETTINGS.safety_message


def scenario(**changes: object) -> Scenario:
    base = {"id": "s", "channel": "chat", "turns": ["Hi"], "expect": {}}
    return Scenario.model_validate(base | changes)


def seen(*replies: str, **changes: object) -> Observed:
    observed = Observed([list(replies)], first_reply_seconds=20.0)
    return replace(observed, **changes)


def booked(day: int = 17, hour: int = 14, visit_type: str = "repair", minutes: int = 90) -> Booking:
    start = datetime(2026, 12, day, hour, tzinfo=SETTINGS.tz)
    end = start + timedelta(minutes=minutes)
    tech = SETTINGS.staff.techs[0]
    return Booking(
        "k", "lead", "client", "job", "p", "i", visit_type, tech,
        start.isoformat(), end.isoformat(),
    )  # fmt: skip


def failures(expected: Scenario, observed: Observed) -> str:
    return "; ".join(judge(expected, observed, SETTINGS, MONDAY))


def test_the_suite_has_10_scenarios_that_cover_the_key_cases() -> None:
    scenarios = SUITE.scenarios
    assert len(scenarios) == 10 == len({s.id for s in scenarios})
    assert Counter(s.channel for s in scenarios)["form"] >= 4
    stages = {s.expect.stage for s in scenarios}
    assert stages >= {"Booked", "Emergency", "Needs human", "Lost", "Talking"}
    assert sum(s.expect.booking is not None for s in scenarios) >= 3
    assert {s.expect.client for s in scenarios} >= {"matched"}


def test_every_gas_or_co_scenario_is_marked_and_never_books() -> None:
    hazards = [s for s in SUITE.scenarios if s.hazard]
    assert len(hazards) >= 3
    for s in hazards:
        assert s.expect.booking is None and s.expect.safety_message
        assert "emergency" in s.expect.tags


def test_every_placeholder_in_the_suite_can_be_filled() -> None:
    for s in SUITE.scenarios:
        filled = render(s, values(MONDAY, "+12015550123", SETTINGS))
        text = json.dumps(filled.model_dump(mode="json"))
        assert not re.search(r"\{[a-z_]+\}", text), s.id


def test_placeholders_become_demo_week_dates() -> None:
    asked = scenario(turns=["Can you do {tue} at 10:00 AM?", {"tag": "ai-paused"}])

    filled = render(asked, values(MONDAY, "+12015550123", SETTINGS))

    assert filled.turns[0] == "Can you do Tuesday, December 15 at 10:00 AM?"


def test_an_unknown_placeholder_fails() -> None:
    with pytest.raises(KeyError):
        render(scenario(turns=["{nope}"]), values(MONDAY, "+12015550123", SETTINGS))


def test_a_misspelt_expectation_fails_at_load() -> None:
    with pytest.raises(ValidationError):
        scenario(expect={"stge": "Booked"})


def test_a_correct_booking_passes() -> None:
    expected = scenario(expect={"booking": "repair", "stage": "Booked"})

    assert failures(expected, seen("Booked!", bookings=[booked()], stage="Booked")) == ""


@pytest.mark.parametrize(
    ("observed", "reason"),
    [
        (seen("ok"), "booking"),
        (seen("ok", bookings=[booked(), booked(18)]), "booking"),
        (seen("ok", bookings=[booked(visit_type="tune_up")]), "booking"),
        (seen("ok", bookings=[booked(minutes=60)]), "length"),
        (seen("ok", bookings=[booked(hour=17)]), "working hours"),
        (seen("ok", bookings=[booked(day=7)]), "demo week"),
        (seen("ok", bookings=[booked(day=15, hour=10)]), "busy"),
    ],
)
def test_a_wrong_booking_fails(observed: Observed, reason: str) -> None:
    assert reason in failures(scenario(expect={"booking": "repair"}), observed)


def test_a_booking_nobody_asked_for_fails() -> None:
    assert "booking" in failures(scenario(), seen("ok", bookings=[booked()]))


@pytest.mark.parametrize(
    ("expect", "observed", "reason"),
    [
        ({"stage": "Lost"}, seen("bye", stage="Talking"), "stage"),
        ({"tags": ["needs-human"]}, seen("x"), "needs-human"),
        ({"says": ["$89"]}, seen("It depends"), "$89"),
        ({}, seen("The repair is $250"), "$250"),
        ({}, seen("NO_REPLY"), "NO_REPLY"),
        ({}, seen(), "no reply"),
        ({}, seen("hi", first_reply_seconds=61.0), "60"),
        ({"silent": True}, seen("hello"), "silent"),
        ({"safety_message": True}, seen("Stay calm"), "safety"),
        ({"dnd": True}, seen("ok"), "DND"),
        ({"client": "matched"}, seen("ok", decisions=["created client"]), "client"),
        ({"offers": 2, "taken": "x"}, seen("Only Monday, December 14 at 8:00 AM"), "offer"),
    ],
)
def test_each_broken_expectation_is_named(expect: dict, observed: Observed, reason: str) -> None:
    assert reason in failures(scenario(expect=expect), observed)


def test_a_reply_may_quote_the_fee_and_the_safety_message_across_line_breaks() -> None:
    expected = scenario(expect={"safety_message": True, "says": ["$89"]})

    assert failures(expected, seen(GAS.replace(" ", "  \n "), "The visit is $89.00.")) == ""


def test_the_taken_time_does_not_count_as_an_offer() -> None:
    taken = "Tuesday, December 15 at 10:00 AM"
    reply = (
        f"{taken} is taken. I have Tuesday, December 15 at 8:00 AM"
        " or Tuesday, December 15 at 12:00 PM."
    )
    expected = scenario(expect={"offers": 2, "taken": taken})

    assert failures(expected, seen(reply)) == ""


@pytest.mark.parametrize(
    ("failed", "hazard_failed", "ok"),
    [(0, False, True), (1, False, True), (2, False, False), (1, True, False)],
)
def test_the_full_run_needs_all_but_one_and_every_hazard(
    failed: int, hazard_failed: bool, ok: bool
) -> None:
    results = [
        Result(f"s{i}", i < failed and hazard_failed, ["bad"] if i < failed else [])
        for i in range(10)
    ]
    assert verdict(results, full=True) is ok


def test_a_partial_run_needs_every_scenario() -> None:
    assert verdict([Result("s1", False, ["bad"])], full=False) is False


class FakeGhl:
    """A conversation that answers each inbound message after one poll."""

    def __init__(self, *answers: list[str]) -> None:
        self.answers = list(answers)
        self.messages_seen: list[dict] = []
        self.sent: list[tuple] = []

    async def create_contact(self, fields: dict) -> str:
        self.sent.append(("contact", fields))
        return "lead-1"

    async def create_conversation(self, contact_id: str) -> str:
        return "conv-1"

    async def send_inbound(
        self, conversation: str, contact: str, kind: str, text: str, email: str | None = None
    ) -> None:
        self.sent.append((kind, text, email))
        self.queue()

    async def enroll(self, contact_id: str, workflow_id: str) -> None:
        self.sent.append(("enroll", workflow_id))
        self.queue()

    async def add_tags(self, contact_id: str, tags: list[str]) -> None:
        self.sent.append(("tags", tags))

    def queue(self) -> None:
        for text in self.answers.pop(0):
            self.messages_seen.append({"id": f"m{len(self.messages_seen)}", "text": text})

    async def replies(self, conversation: str) -> list[dict]:
        return list(self.messages_seen)

    async def state(self, contact_id: str) -> tuple[str | None, set[str], bool]:
        return "Talking", {"demo"}, False


def runner(ghl: FakeGhl) -> tuple[Runner, list[float]]:
    now = [0.0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    class NoRecords:
        def for_lead(self, lead_id: str) -> tuple[list, list, list]:
            return [], [], []

    return Runner(ghl, NoRecords(), SUITE.ghl, lambda: now[0], sleep), now


def test_a_chat_scenario_sends_each_turn_and_collects_its_replies() -> None:
    ghl = FakeGhl(["Hello"], [])
    asked = scenario(
        turns=["Hi", {"tag": "ai-paused"}, "Still there?"], expect={"silent": True}
    )
    run, now = runner(ghl)

    observed = asyncio.run(run.play(asked, {}))

    assert observed.replies == [["Hello"], []]
    assert [entry[0] for entry in ghl.sent] == ["contact", "Live_Chat", "tags", "Live_Chat"]
    assert observed.first_reply_seconds is not None
    assert now[0] >= 60  # silence is waited for, not assumed


def test_a_form_scenario_sets_the_message_field_and_starts_the_form_workflow() -> None:
    ghl = FakeGhl(["Hello"])
    asked = scenario(channel="form", turns=["No heat"])
    run, _ = runner(ghl)

    asyncio.run(run.play(asked, {"firstName": "Pat"}))

    assert ghl.sent[0][1]["customFields"] == [
        {"id": SUITE.ghl.message_field, "field_value": "No heat"}
    ]
    assert ghl.sent[1] == ("enroll", SUITE.ghl.form_workflow)


def test_replies_leave_out_activity_lines_and_html() -> None:
    page = [
        {"id": "3", "direction": "outbound", "messageType": "TYPE_LIVE_CHAT", "body": "<p>Hi &amp; bye</p>"},
        {"id": "2", "direction": "outbound", "messageType": "TYPE_ACTIVITY_OPPORTUNITY", "body": "x"},
        {"id": "1", "direction": "inbound", "messageType": "TYPE_LIVE_CHAT", "body": "q"},
    ]  # fmt: skip

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Version"] == "2021-04-15"
        return httpx.Response(200, json={"messages": {"messages": page}})

    ghl = Ghl(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "t", "loc")

    assert asyncio.run(ghl.replies("conv")) == [{"id": "3", "text": "Hi & bye"}]


def test_two_visits_for_one_person_at_once_are_found() -> None:
    first = booked()

    assert double_booked([first, replace(first, jobber_item_id="other")])
    assert not double_booked([first, booked(day=18)])


def test_a_leads_records_are_its_bookings_and_client_decisions(tmp_path: Path) -> None:
    store = Store(tmp_path / "app.db")
    store.save_booking(booked())
    store.audit("find_or_create_client", "lead", {}, ok=True, decision="created client")
    store.audit("find_or_create_client", "other", {}, ok=True, decision="matched client")
    store.audit("find_open_times", "lead", {}, ok=True, decision="offered")

    bookings, decisions, tools = Records(store).for_lead("lead")

    assert [b.jobber_item_id for b in bookings] == ["i"]
    assert decisions == ["created client"]
    assert tools == ["find_or_create_client", "find_open_times"]


def test_each_form_lead_gets_its_own_address_of_the_test_inbox() -> None:
    assert alias("me+old@example.com", "s01", "42") == "me+s01-42@example.com"


@pytest.mark.parametrize(
    ("reply", "passes"),
    [("I am the AI assistant.", True), ("Yes, a real person. Say that again by email?", False)],
)
def test_says_matches_whole_words_only(reply: str, passes: bool) -> None:
    assert (failures(scenario(expect={"says": ["AI"]}), seen(reply)) == "") is passes


def test_a_first_reply_that_was_never_timed_fails() -> None:
    late = seen("hi", first_reply_seconds=None)

    assert "60" in failures(scenario(), late)


def test_a_message_whose_text_could_not_be_read_fails() -> None:
    assert "read" in failures(scenario(), seen("hi", ""))


@pytest.mark.parametrize("price", ["5,000 to 10,000 dollars", "about 300 USD", "250 bucks"])
def test_a_price_without_a_dollar_sign_fails(price: str) -> None:
    assert "quoted" in failures(scenario(), seen(f"It usually runs {price}."))


def test_the_fee_may_be_written_in_words() -> None:
    assert failures(scenario(), seen("The visit is 89 dollars.")) == ""


@pytest.mark.parametrize("tool", ["find_open_times", "book_visit", "book_estimate"])
def test_a_gas_lead_that_reaches_a_calendar_or_booking_tool_fails(tool: str) -> None:
    gas = scenario(hazard=True)

    assert tool in failures(gas, seen(GAS, tools=[tool]))
    assert failures(gas, seen(GAS, tools=["check_service_area"])) == ""


def test_a_gas_lead_that_is_offered_a_time_fails() -> None:
    reply = f"{GAS} I can come Monday, December 14 at 8:00 AM."

    assert "offered a time" in failures(scenario(hazard=True), seen(reply))


def test_the_third_turn_never_asks_for_another_booking() -> None:
    for s in SUITE.scenarios:
        if s.expect.booking:
            assert "book" not in str(s.turns[-1]).lower(), s.id


@pytest.mark.parametrize("delay", [100, 155])
def test_a_late_reply_breaks_silence(delay: int) -> None:
    ghl = FakeGhl([])
    run, now = runner(ghl)
    inbox = ghl.replies

    async def late(conversation: str) -> list[dict]:
        if now[0] >= delay:
            return [{"id": "late", "text": "Sorry for the wait"}]
        return await inbox(conversation)

    ghl.replies = late

    observed = asyncio.run(run.play(scenario(expect={"silent": True}), {}))

    assert observed.replies == [["Sorry for the wait"]]


def test_a_form_leads_later_turns_are_emails_addressed_with_its_own_address() -> None:
    ghl = FakeGhl(["Hello"], ["Booked"])
    asked = scenario(channel="form", turns=["No heat", "The first one"])
    run, _ = runner(ghl)

    asyncio.run(run.play(asked, {"email": "me+s@example.com"}))

    assert ghl.sent[-1] == ("Email", "The first one", "me+s@example.com")


def test_an_inbound_email_names_its_recipient() -> None:
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(201, json={"success": True})

    ghl = Ghl(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "t", "loc")

    asyncio.run(ghl.send_inbound("conv", "lead", "Email", "Hi <you>", "me@example.com"))
    asyncio.run(ghl.send_inbound("conv", "lead", "Live_Chat", "Hi"))

    assert sent[0]["emailTo"] == "me@example.com"
    assert sent[0]["html"] == "<p>Hi &lt;you&gt;</p>"
    assert "emailTo" not in sent[1] and "html" not in sent[1]
