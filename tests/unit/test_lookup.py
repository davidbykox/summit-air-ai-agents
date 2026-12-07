"""my_visits: finds the customer by phone or email, then reads their visits from Jobber."""

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from booking_core.clients import Client, Clients, Property
from booking_core.lookup import Upcoming, VisitLookup
from booking_core.settings import load_settings
from booking_core.store import Store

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
