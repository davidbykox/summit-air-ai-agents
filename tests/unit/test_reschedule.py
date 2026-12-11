import asyncio
from datetime import UTC
from pathlib import Path

import pytest

from booking_core.slots import Busy, label
from booking_core.store import Booking
from tests.unit.test_booking import ADVISOR, TECH_A, Desk, at

FOREVER = "2000-01-01T00:00:00"


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def call(desk: Desk, lead: str, who: str) -> None:
    desk.store.remember_call(lead, who, "2026-11-30T05:00:00", FOREVER)


def book(desk: Desk, start=at(2, 10), lead: str = "call-A", who: str | None = "h1") -> dict:
    if who is not None:
        call(desk, lead, who)
    return desk.book(desk.token(start, lead=lead), lead_id=lead)


def move(desk: Desk, start=at(3, 10), lead: str = "call-A", **token) -> dict:
    slot_id = desk.token(start, lead=lead, **token)
    return asyncio.run(desk.bookings.reschedule_visit(lead, slot_id))


def only_row(desk: Desk) -> Booking:
    (row,) = desk.store.demo_bookings()
    return row


def test_a_booked_visit_moves_to_a_new_free_time(desk: Desk) -> None:
    book(desk)

    reply = move(desk)

    assert reply["ok"] is True and reply["was"] == label(at(2, 10))
    assert reply["label"] == label(at(3, 10))
    assert len(desk.schedule.created) == 2
    assert desk.schedule.removed == [("job", "parent-1")]
    row = only_row(desk)
    assert row.start_at == at(3, 10).astimezone(UTC).isoformat() and row.moves == 1


def test_a_caller_who_calls_back_can_move_their_visit(desk: Desk) -> None:
    book(desk, lead="call-A")
    call(desk, "call-C", "h1")

    reply = move(desk, lead="call-C")

    assert reply["ok"] is True
    assert only_row(desk).lead_id == "call-A"


def test_a_booking_from_another_number_cannot_be_moved(desk: Desk) -> None:
    book(desk, lead="call-A")
    call(desk, "call-B", "h2")

    reply = move(desk, lead="call-B")

    assert reply["error"] == "CANNOT_MOVE"
    assert len(desk.schedule.created) == 1 and desk.schedule.removed == []


def test_a_hidden_number_can_move_only_a_visit_from_this_call(desk: Desk) -> None:
    book(desk, lead="call-A", who=None)

    assert move(desk, lead="call-B")["error"] == "CANNOT_MOVE"
    assert move(desk, lead="call-A")["ok"] is True


def test_a_slot_signed_for_another_call_is_refused(desk: Desk) -> None:
    book(desk)
    slot_id = desk.token(at(3, 10), lead="call-B")

    reply = asyncio.run(desk.bookings.reschedule_visit("call-A", slot_id))

    assert reply["error"] == "BAD_INPUT" and len(desk.schedule.created) == 1


def test_the_newest_of_two_bookings_is_moved(desk: Desk) -> None:
    book(desk, at(2, 10))
    book(desk, at(3, 14))

    reply = move(desk, at(4, 10))

    assert reply["was"] == label(at(3, 14))


def test_moving_twice_with_the_same_slot_moves_once(desk: Desk) -> None:
    book(desk)
    slot_id = desk.token(at(3, 10), lead="call-A")

    first = asyncio.run(desk.bookings.reschedule_visit("call-A", slot_id))
    second = asyncio.run(desk.bookings.reschedule_visit("call-A", slot_id))

    assert first["ok"] and second["ok"]
    assert len(desk.schedule.created) == 2 and only_row(desk).moves == 1


def test_a_lost_reply_is_found_on_retry(desk: Desk) -> None:
    book(desk)
    slot_id = desk.token(at(3, 10), lead="call-A")
    desk.schedule.lose_reply = True

    lost = asyncio.run(desk.bookings.reschedule_visit("call-A", slot_id))
    retry = asyncio.run(desk.bookings.reschedule_visit("call-A", slot_id))

    assert lost["error"] == "UPSTREAM_DOWN" and retry["ok"] is True
    assert len(desk.schedule.created) == 2
    assert desk.schedule.removed == [("job", "parent-1")] and only_row(desk).moves == 1


def test_a_refused_create_leaves_the_old_visit_untouched(desk: Desk) -> None:
    book(desk)
    before = only_row(desk)
    desk.schedule.refuse = True

    reply = move(desk)

    assert reply["error"] == "UPSTREAM_DOWN"
    assert only_row(desk) == before and desk.schedule.removed == []


def test_a_refused_removal_still_moves_and_queues_the_old_visit(desk: Desk) -> None:
    book(desk)
    desk.schedule.refuse_removal = True

    reply = move(desk)

    assert reply["ok"] is True and only_row(desk).moves == 1
    assert desk.store.stale_items() == [("parent-1", "job")]


def test_the_time_being_left_counts_as_free(desk: Desk) -> None:
    book(desk, at(2, 10))

    assert move(desk, at(2, 10, 30), staff=TECH_A)["ok"] is True


def test_a_taken_time_offers_two_others(tmp_path: Path) -> None:
    desk = Desk(tmp_path, Busy(TECH_A, at(3, 10), at(3, 11, 30)))
    book(desk)

    reply = move(desk, at(3, 10), staff=TECH_A)

    assert reply["error"] == "SLOT_TAKEN" and len(reply["alternatives"]) == 2


def test_moves_stop_at_the_cap(desk: Desk) -> None:
    book(desk, lead="call-A")
    for lead in ("call-C", "call-E", "call-G"):
        call(desk, lead, "h1")
    replies = [move(desk, at(3 + n, 10), lead=lead) for n, lead in enumerate(("call-C", "call-E", "call-G"))]

    assert [r["ok"] for r in replies] == [True, True, False]
    assert replies[2]["error"] == "CANNOT_MOVE"


def test_a_visit_about_to_start_cannot_be_moved(desk: Desk) -> None:
    book(desk)
    desk.now = at(2, 9, 30)

    assert move(desk)["error"] == "CANNOT_MOVE"


def test_a_past_visit_cannot_be_moved(desk: Desk) -> None:
    book(desk)
    desk.now = at(2, 12)

    assert move(desk, at(3, 10))["error"] == "CANNOT_MOVE"


def test_another_visit_type_cannot_move_it(desk: Desk) -> None:
    book(desk)

    reply = move(desk, at(3, 10), visit_type="tune_up")

    assert reply["error"] == "CANNOT_MOVE"


def test_a_booking_without_a_property_cannot_be_moved(desk: Desk) -> None:
    desk.store.save_booking(
        Booking(
            "old-key", "call-A", "client-A", "job", "parent-0", "item-0", "repair", TECH_A,
            at(2, 10).astimezone(UTC).isoformat(),
            at(2, 11, 30).astimezone(UTC).isoformat(),
        )
    )  # fmt: skip

    assert move(desk)["error"] == "CANNOT_MOVE"


def test_an_estimate_moves_as_an_assessment(desk: Desk) -> None:
    call(desk, "call-A", "h1")
    desk.estimate(desk.token(at(2, 10), ADVISOR, "estimate", "call-A"), lead_id="call-A")

    reply = move(desk, at(3, 10), staff=ADVISOR, visit_type="estimate")

    assert reply["ok"] is True
    assert [kind for kind, _, _ in desk.schedule.created] == ["assessment", "assessment"]
    assert desk.schedule.removed == [("assessment", "parent-1")]


def test_a_flagged_lead_is_not_confirmed_by_a_retry(desk: Desk) -> None:
    book(desk)
    slot_id = desk.token(at(3, 10), lead="call-A")
    desk.schedule.lose_reply = True
    asyncio.run(desk.bookings.reschedule_visit("call-A", slot_id))
    desk.store.flag("call-A", "job", "made at the wrong time")

    retry = asyncio.run(desk.bookings.reschedule_visit("call-A", slot_id))

    assert retry["error"] == "UPSTREAM_DOWN" and only_row(desk).moves == 0


def test_a_repeated_move_still_names_the_time_it_left(desk: Desk) -> None:
    book(desk)
    slot_id = desk.token(at(3, 10), lead="call-A")

    asyncio.run(desk.bookings.reschedule_visit("call-A", slot_id))
    again = asyncio.run(desk.bookings.reschedule_visit("call-A", slot_id))

    assert again["was"] == label(at(2, 10))
