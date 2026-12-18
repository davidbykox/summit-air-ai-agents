"""my_visits: finds the customer by phone or email, then reads their visits from Jobber."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from booking_core.clients import Client, Clients, Property
from booking_core.lookup import Upcoming, VisitLookup
from booking_core.settings import load_settings
from booking_core.store import Booking, Store

from test_clients import FakeDirectory, existing

SETTINGS = load_settings(Path(__file__).parents[2] / "settings.yaml")
NOW = datetime(2026, 11, 30, 9, tzinfo=ZoneInfo("America/New_York"))


class FakeCalendar:
    def __init__(self, *items: tuple[str, Upcoming]) -> None:
        self.items = items  # (property id, visit)

    async def upcoming(self, property_ids: list[str], start: datetime, end: datetime):
        return [v for pid, v in self.items if pid in property_ids and start <= v.start < end]


def look(tmp_path: Path, clients: list[Client], calendar: FakeCalendar, **asked: str) -> dict:
    store = Store(tmp_path / "app.db")
    lookup = VisitLookup(
        Clients(FakeDirectory(*clients), store, SETTINGS), calendar, store, lambda: NOW
    )
    return asyncio.run(lookup.my_visits("any-lead", **({"phone": "212-555-0100"} | asked)))


def visit(days: int, hour: int, kind: str = "visit") -> Upcoming:
    return Upcoming(NOW + timedelta(days=days, hours=hour - 9), kind)


def test_a_customer_is_found_by_phone_and_sees_their_upcoming_visits(tmp_path: Path) -> None:
    calendar = FakeCalendar(("client-1-home", visit(1, 10)), ("client-1-home", visit(3, 14, "estimate")))

    reply = look(tmp_path, [existing()], calendar)

    assert reply == {
        "ok": True,
        "visits": [
            {"label": "Tuesday, December 1 at 10:00 AM", "type": "visit"},
            {"label": "Thursday, December 3 at 2:00 PM", "type": "estimate"},
        ],
    }


def test_the_email_finds_them_when_the_phone_does_not(tmp_path: Path) -> None:
    calendar = FakeCalendar(("client-1-home", visit(1, 10)))

    reply = look(tmp_path, [existing()], calendar, phone="212-555-9999", email="PAT@example.com")

    assert len(reply["visits"]) == 1


def test_an_unknown_customer_has_no_visits_and_nobody_elses_show(tmp_path: Path) -> None:
    calendar = FakeCalendar(("client-1-home", visit(1, 10)))

    reply = look(tmp_path, [existing()], calendar, phone="212-555-9999")

    assert reply == {"ok": True, "visits": []}


def test_a_past_visit_is_not_listed(tmp_path: Path) -> None:
    calendar = FakeCalendar(("client-1-home", visit(-1, 10)))

    assert look(tmp_path, [existing()], calendar)["visits"] == []


def test_an_unreadable_phone_is_bad_input(tmp_path: Path) -> None:
    reply = look(tmp_path, [existing()], FakeCalendar(), phone="{{contact.phone}}")

    assert reply["error"] == "BAD_INPUT"


# who_am_i: the caller is known from caller ID, through the bookings made from their number.
def booked_row(key: str, start: datetime, summary: str = "", cancelled: int = 0) -> Booking:
    return Booking(
        key, "call-1", "client-1", "job", "job-1", "visit-1", "repair", "tech-a",
        start.astimezone(UTC).isoformat(), (start + timedelta(hours=1)).astimezone(UTC).isoformat(),
        summary=summary, caller="hash-1", cancelled=cancelled,
    )  # fmt: skip


def who(tmp_path: Path, rows: list[Booking], calendar: FakeCalendar, call: str = "call-2") -> dict:
    store = Store(tmp_path / "app.db")
    store.remember_call("call-2", "hash-1", "2026-11-30T05:00:00", "2000-01-01T00:00:00")
    store.remember_call("call-hidden", "", "2026-11-30T05:00:00", "2000-01-01T00:00:00")
    store.remember_call("call-new", "hash-9", "2026-11-30T05:00:00", "2000-01-01T00:00:00")
    for row in rows:
        store.save_booking(row)
    pat = replace(existing(), first_name="Pat")
    lookup = VisitLookup(Clients(FakeDirectory(pat), store, SETTINGS), calendar, store, lambda: NOW)
    return asyncio.run(lookup.who_am_i(call))


def test_a_known_caller_gets_a_first_name_and_the_problem_of_their_agent_booked_visit(
    tmp_path: Path,
) -> None:
    mine = visit(1, 10)
    calendar = FakeCalendar(("client-1-home", mine), ("client-1-home", visit(3, 14, "estimate")))
    rows = [booked_row("k1", mine.start, "AC blowing warm air")]

    reply = who(tmp_path, rows, calendar)

    assert reply == {
        "ok": True,
        "known": True,
        "first_name": "Pat",
        "visits": [
            {"label": "Tuesday, December 1 at 10:00 AM", "type": "visit", "problem": "AC blowing warm air"},
            {"label": "Thursday, December 3 at 2:00 PM", "type": "estimate"},
        ],
    }  # fmt: skip


def test_nothing_but_the_first_name_identifies_the_caller(tmp_path: Path) -> None:
    calendar = FakeCalendar(("client-1-home", visit(1, 10)))
    rows = [booked_row("k1", visit(1, 10).start, "furnace noisy")]

    text = str(who(tmp_path, rows, calendar))

    for private in ("client-1", "pat@example.com", "212", "Elm", "10001", "hash-1"):
        assert private not in text


def test_a_cancelled_visit_is_not_listed_and_a_hidden_problem_is_left_out(tmp_path: Path) -> None:
    gone, kept = visit(1, 10), visit(2, 10)
    calendar = FakeCalendar(("client-1-home", gone), ("client-1-home", kept))
    rows = [booked_row("k1", gone.start, "x", cancelled=1), booked_row("k2", kept.start, "")]

    reply = who(tmp_path, rows, calendar)

    assert reply["visits"] == [{"label": "Wednesday, December 2 at 10:00 AM", "type": "visit"}]


def test_a_number_that_never_booked_here_is_unknown(tmp_path: Path) -> None:
    calendar = FakeCalendar(("client-1-home", visit(1, 10)))

    reply = who(tmp_path, [booked_row("k1", visit(1, 10).start)], calendar, call="call-new")

    assert reply == {"ok": True, "known": False}


def test_a_hidden_number_or_an_unknown_call_has_no_caller_id(tmp_path: Path) -> None:
    for call in ("call-hidden", "call-never-seen"):
        assert who(tmp_path, [], FakeCalendar(), call=call)["error"] == "NO_CALLER_ID"
