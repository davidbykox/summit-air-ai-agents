import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from test_booking import SETTINGS, FakeSchedule
from test_clients import FakeDirectory

from booking_core.clients import Clients
from booking_core.jobber import JobberUnavailable
from booking_core.slots import Busy
from booking_core.store import Booking, Store
from scripts.demo_state import DemoState, demo_start, load_demo_state, save_demo_state
from scripts.ghl import Ghl
from scripts.jobber_cleanup import cleanup
from scripts.reset import demo_notes, pick_week, reset
from scripts.seed import busy_slots

MONDAY = date(2026, 12, 7)
CLOSED = {"jobClose": {"userErrors": []}}
ARCHIVED = {"clientArchive": {"userErrors": []}}


def booking(number: int, kind: str = "job", client: str = "client-1") -> Booking:
    return Booking(
        f"key-{number}", f"lead-{number}", client, kind, f"parent-{number}", f"item-{number}",
        "repair", "tech-a", "2026-12-01T15:00:00+00:00", "2026-12-01T16:30:00+00:00",
    )  # fmt: skip


def test_the_demo_state_survives_a_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "settings.local.yaml"
    assert load_demo_state(path) is None
    assert demo_start(path, SETTINGS) is None

    save_demo_state(path, DemoState(week=MONDAY, busy_jobs=("job-1",)))

    assert load_demo_state(path) == DemoState(week=MONDAY, busy_jobs=("job-1",))
    assert demo_start(path, SETTINGS) == datetime(2026, 12, 7, tzinfo=SETTINGS.tz)


@pytest.mark.parametrize(
    ("today", "week"),
    [(date(2026, 11, 29), date(2026, 11, 30)), (date(2026, 11, 30), MONDAY)],
)
def test_the_demo_week_is_the_next_monday(today: date, week: date) -> None:
    assert asyncio.run(pick_week(FakeSchedule(), SETTINGS, today)) == week


def test_the_notes_name_the_taken_time_and_this_weeks_returning_customer() -> None:
    assert demo_notes(date(2026, 12, 7)) == [
        "Taken time: Tuesday, December 08 at 10:00 AM",
        "Returning customer: Rita Return, 646-555-0150, returning-50@example.com",
    ]


def test_a_week_with_anything_on_the_calendar_is_skipped() -> None:
    start = datetime(2026, 12, 2, 9, tzinfo=SETTINGS.tz)
    calendar = FakeSchedule(Busy(None, start, start + timedelta(hours=1)))

    assert asyncio.run(pick_week(calendar, SETTINGS, date(2026, 11, 29))) == MONDAY


def test_the_seeded_visits_fit_working_hours_and_fill_tuesday_at_ten() -> None:
    slots = busy_slots(MONDAY, SETTINGS)

    for slot in slots:
        opens, closes = SETTINGS.working_window(slot.start.date())
        assert opens <= slot.start < slot.end <= closes
    tuesday_ten = datetime(2026, 12, 8, 10, tzinfo=SETTINGS.tz)
    assert {s.staff_id for s in slots if s.start == tuesday_ten} == set(SETTINGS.staff.techs)


def test_cleanup_closes_the_work_before_archiving_each_client_once(wire) -> None:
    requested = {"requestArchive": {"userErrors": []}}
    jobber = wire(CLOSED, requested, CLOSED, ARCHIVED)

    warnings = asyncio.run(
        cleanup(jobber.client, [booking(1), booking(2, "assessment")], ["busy-1"])
    )

    assert warnings == []
    assert [sent["variables"]["id"] for sent in jobber.sent] == [
        "parent-1",
        "parent-2",
        "busy-1",
        "client-1",
    ]
    assert "DESTROY_ALL" in jobber.sent[0]["query"]


def test_cleanup_keeps_the_seeded_campaign_clients(wire) -> None:
    jobber = wire({"requestArchive": {"userErrors": []}})
    reconfirm = replace(booking(1, "assessment"), source="reactivation")

    asyncio.run(cleanup(jobber.client, [reconfirm], []))

    assert [sent["variables"]["id"] for sent in jobber.sent] == ["parent-1"]


def test_a_refused_cleanup_is_reported_and_the_rest_still_runs(wire) -> None:
    refused = {"jobClose": {"userErrors": [{"message": "already closed", "path": ["jobId"]}]}}
    jobber = wire(refused, ARCHIVED)

    warnings = asyncio.run(cleanup(jobber.client, [booking(1)], []))

    assert len(jobber.sent) == 2
    assert "parent-1" in warnings[0] and "already closed" in warnings[0]


def ghl_with(handler: Callable[[httpx.Request], httpx.Response]) -> Ghl:
    return Ghl(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "token", "loc-1")


def test_every_contact_is_found_across_pages() -> None:
    sent: list[httpx.Request] = []
    pages = [
        {
            "contacts": [{"id": "c1", "tags": ["demo"]}, {"id": "c2", "tags": ["demo-2"]}],
            "meta": {"startAfterId": "c2", "startAfter": 5},
        },
        {"contacts": [{"id": "c3", "tags": ["emergency", "demo"]}], "meta": {}},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=pages[len(sent) - 1])

    found = asyncio.run(ghl_with(handler).all_contacts())

    assert [contact["id"] for contact in found] == ["c1", "c2", "c3"]
    assert sent[0].url.path == "/contacts/"
    assert sent[0].url.params["locationId"] == "loc-1"
    assert sent[1].url.params["startAfterId"] == "c2"
    assert sent[0].headers["Authorization"] == "Bearer token"
    assert sent[0].headers["Version"] == "2021-07-28"


def test_paging_stops_at_an_empty_page_even_if_it_still_names_a_next_one() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        assert len(sent) < 3, "asked past the empty page"
        contacts = [{"id": "c1", "tags": ["demo"]}] if len(sent) == 1 else []
        meta = {"startAfterId": "c1", "startAfter": 5}
        return httpx.Response(200, json={"contacts": contacts, "meta": meta})

    assert len(asyncio.run(ghl_with(handler).all_contacts())) == 1


class FakeGhl:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def all_contacts(self) -> list[dict]:
        return [{"id": "c1", "tags": ["demo"]}]

    async def delete_contact(self, contact_id: str) -> None:
        self.deleted.append(contact_id)


def run_reset(tmp_path: Path, wire, calendar: FakeSchedule, ghl: FakeGhl, store: Store):
    jobber = wire(*[CLOSED | ARCHIVED] * 20)
    clients = Clients(FakeDirectory(), store, SETTINGS)
    state = tmp_path / "settings.local.yaml"
    today = date(2026, 11, 29)
    return asyncio.run(
        reset(jobber.client, calendar, clients, ghl, store, SETTINGS, state, today)
    )


def test_two_resets_in_a_row_move_to_fresh_weeks(tmp_path: Path, wire) -> None:
    store, calendar, ghl = Store(tmp_path / "reset.db"), FakeSchedule(), FakeGhl()
    store.save_booking(booking(1))
    store.audit("book_visit", "lead-1", {}, ok=True)
    store.flag("lead-1", "job", "wrong")

    first = run_reset(tmp_path, wire, calendar, ghl, store)
    second = run_reset(tmp_path, wire, calendar, ghl, store)

    assert (first.state.week, second.state.week) == (date(2026, 11, 30), MONDAY)
    assert load_demo_state(tmp_path / "settings.local.yaml") == second.state
    assert len(calendar.created) == 2 * len(busy_slots(MONDAY, SETTINGS))
    assert ghl.deleted == ["c1", "c1"]
    assert store.demo_bookings() == [] and store.audit_rows() == []
    assert store.flag_reason("lead-1", "job") is None


def test_a_reset_that_fails_keeps_its_record_of_what_to_archive(tmp_path: Path, wire) -> None:
    store, calendar, ghl = Store(tmp_path / "reset.db"), FakeSchedule(), FakeGhl()
    store.save_booking(booking(1))
    calendar.lose_reply = True  # the first seeded visit times out

    with pytest.raises(JobberUnavailable):
        run_reset(tmp_path, wire, calendar, ghl, store)

    assert store.demo_bookings() == [booking(1)]
    assert ghl.deleted == []
