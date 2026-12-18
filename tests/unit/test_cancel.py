import asyncio
from datetime import datetime
from pathlib import Path

import pytest

from booking_core.slots import label
from booking_core.store import Booking
from tests.unit.test_booking import SETTINGS, Desk, at
from tests.unit.test_reschedule import book, call, only_row
from voice_line.feed import build_feed


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def cancel(desk: Desk, lead: str = "call-A", visit_type: str = "repair") -> dict:
    return asyncio.run(desk.bookings.cancel_visit(lead, visit_type))


def on_board(desk: Desk) -> list:
    now = datetime(2026, 11, 30, 0, tzinfo=at(1, 0).tzinfo)
    return build_feed(desk.store, SETTINGS, now)["visits"]


def test_a_caller_cancels_their_own_visit(desk: Desk) -> None:
    book(desk)
    assert len(on_board(desk)) == 1

    reply = cancel(desk)

    assert reply == {"ok": True, "label": label(at(2, 10))}
    assert desk.schedule.removed == [("job", "parent-1")]
    assert only_row(desk).cancelled == 1
    assert on_board(desk) == []


def test_a_caller_who_calls_back_can_cancel_but_only_once(desk: Desk) -> None:
    book(desk, lead="call-A")
    call(desk, "call-C", "h1")

    assert cancel(desk, "call-C")["ok"] is True
    assert cancel(desk, "call-C")["error"] == "CANNOT_CANCEL"
    assert len(desk.schedule.removed) == 1


def test_another_numbers_visit_or_none_at_all_cannot_be_cancelled(desk: Desk) -> None:
    book(desk, lead="call-A")
    call(desk, "call-B", "h2")

    assert cancel(desk, "call-B")["error"] == "CANNOT_CANCEL"
    assert cancel(desk, "call-A", "tune_up")["error"] == "CANNOT_CANCEL"
    assert desk.schedule.removed == [] and only_row(desk).cancelled == 0


def test_a_visit_about_to_start_cannot_be_cancelled(desk: Desk) -> None:
    book(desk, at(1, 8))
    desk.now = at(1, 7, 50)

    assert cancel(desk)["error"] == "CANNOT_CANCEL"
    assert desk.schedule.removed == []


def test_when_jobber_fails_the_visit_stays_booked(desk: Desk) -> None:
    book(desk)
    desk.schedule.refuse_removal = True

    reply = cancel(desk)

    assert reply["error"] == "UPSTREAM_DOWN"
    assert only_row(desk).cancelled == 0 and len(on_board(desk)) == 1


def test_a_cancelled_visit_is_not_moved_and_its_time_can_be_booked_again(desk: Desk) -> None:
    book(desk)
    cancel(desk)

    again = desk.book(desk.token(at(2, 10), lead="call-A"), lead_id="call-A")

    assert again["ok"] is True
    rows: list[Booking] = desk.store.demo_bookings()
    assert [row.cancelled for row in rows] == [1, 0]
