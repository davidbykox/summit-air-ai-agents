from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from booking_core.settings import VisitType, load_settings
from booking_core.slots import Busy, Slot, free_slots

SETTINGS = load_settings(Path(__file__).parents[2] / "settings.yaml")
NY = ZoneInfo("America/New_York")
TECH_A, TECH_B = SETTINGS.staff.techs
ADVISOR = SETTINGS.staff.advisor[0]


def at(day: int, hour: int, minute: int = 0) -> datetime:
    """Local time in the week of Monday 30 November 2026; day 1 is that Monday."""
    return datetime(2026, 11, 30, hour, minute, tzinfo=NY) + timedelta(days=day - 1)


EARLY = at(1, 5)


def every_slot(
    visit_type: VisitType, now: datetime = EARLY, busy: tuple[Busy, ...] = ()
) -> list[Slot]:
    return free_slots(now, visit_type, busy, SETTINGS, limit=1000)


def starts(slots: list[Slot]) -> list[datetime]:
    return [slot.start for slot in slots]


def test_the_two_earliest_slots_are_on_different_days() -> None:
    assert starts(free_slots(EARLY, "repair", (), SETTINGS)) == [at(1, 8), at(2, 8)]


def test_one_open_day_gives_its_two_earliest_slots() -> None:
    later_days = Busy(None, at(2, 0), at(8, 0))

    assert starts(free_slots(EARLY, "repair", [later_days], SETTINGS)) == [at(1, 8), at(1, 8, 30)]


def test_each_offered_start_time_appears_once_with_the_first_free_tech() -> None:
    slots = every_slot("repair")

    assert len(set(starts(slots))) == len(slots)
    assert {slot.staff_id for slot in slots} == {TECH_A}
    assert slots[0] == Slot(at(1, 8), at(1, 9, 30), TECH_A, "repair")


def test_a_busy_block_removes_only_the_slots_it_overlaps() -> None:
    busy = (Busy(TECH_A, at(1, 10), at(1, 11)), Busy(TECH_B, at(1, 10), at(1, 11)))
    monday = [start for start in starts(every_slot("tune_up", busy=busy)) if start.day == 30]

    assert at(1, 9) in monday  # ends as the block starts
    assert at(1, 11) in monday  # starts as the block ends
    assert not {at(1, 9, 30), at(1, 10), at(1, 10, 30)} & set(monday)


def test_another_tech_covers_a_busy_one() -> None:
    busy = [Busy(TECH_A, at(1, 10), at(1, 12))]
    offered = free_slots(EARLY, "repair", busy, SETTINGS, preferred=at(1, 10))

    assert [(slot.start, slot.staff_id) for slot in offered] == [(at(1, 10), TECH_B)]


def test_a_routine_visit_cannot_take_the_last_free_tech_in_an_emergency_block() -> None:
    busy = (Busy(TECH_A, at(1, 8), at(1, 9, 30)),)
    repairs = starts(every_slot("repair", busy=busy))
    emergency = every_slot("emergency", busy=busy)[0]

    assert repairs[0] == at(1, 9, 30)  # Tech A again; Tech B stays free until 10:00
    assert (emergency.start, emergency.staff_id) == (at(1, 8), TECH_B)


def test_a_routine_visit_may_end_as_a_reserved_block_starts() -> None:
    busy = (Busy(TECH_A, at(1, 14), at(1, 16)),)
    monday = [start for start in starts(every_slot("repair", busy=busy)) if start.day == 30]

    assert at(1, 12, 30) in monday  # ends 14:00
    assert at(1, 13) not in monday  # would leave nobody for the 14:00 block
    assert at(1, 16) in monday


def test_routine_visits_are_still_offered_on_a_fully_reserved_saturday() -> None:
    assert starts(every_slot("repair", now=at(6, 5)))[0] == at(6, 9)


def test_a_visit_with_no_assigned_user_blocks_all_staff() -> None:
    busy = (Busy(None, at(1, 8), at(1, 18)),)

    assert starts(every_slot("repair", busy=busy))[0] == at(2, 8)
    assert starts(every_slot("estimate", busy=busy))[0] == at(2, 8)


def test_busy_times_in_utc_block_the_same_moment() -> None:
    busy = (Busy(None, at(1, 8).astimezone(UTC), at(1, 18).astimezone(UTC)),)

    assert starts(every_slot("repair", busy=busy))[0] == at(2, 8)


def test_an_estimate_goes_to_the_advisor() -> None:
    first = every_slot("estimate")[0]

    assert (first.staff_id, first.end - first.start) == (ADVISOR, timedelta(hours=2))
    assert first.start == at(1, 8)  # tech emergency blocks do not hold the advisor back


def test_slots_stay_inside_working_hours_and_skip_sunday() -> None:
    estimates = every_slot("estimate")
    saturday = [slot for slot in estimates if slot.start.date() == at(6, 0).date()]

    assert saturday[-1].end == at(6, 13)
    assert not [slot for slot in estimates if slot.start.date() == at(7, 0).date()]
    assert max(slot.end for slot in estimates if slot.start.day == 1) == at(2, 18)


def test_the_search_covers_today_and_the_next_six_days() -> None:
    last = every_slot("repair", now=at(2, 5))[-1].start

    assert last.date() == at(8, 0).date()  # the following Monday


@pytest.mark.parametrize(
    ("now", "first"),
    [
        (at(1, 9), at(1, 10)),  # 60 minutes ahead
        (at(1, 9, 10), at(1, 10, 30)),  # rounded up to the grid
        (at(1, 17), at(2, 8)),  # nothing left today
    ],
)
def test_the_first_slot_respects_lead_time_and_grid(now: datetime, first: datetime) -> None:
    assert every_slot("repair", now=now)[0].start == first


def test_emergency_uses_only_reserved_blocks_today_and_tomorrow() -> None:
    assert starts(every_slot("emergency")) == [at(1, 8), at(1, 14), at(2, 8), at(2, 14)]


def test_emergency_on_saturday_has_nothing_on_sunday() -> None:
    assert starts(every_slot("emergency", now=at(6, 5))) == [at(6, 9), at(6, 11)]


def test_a_free_preferred_time_is_the_only_offer() -> None:
    offered = free_slots(EARLY, "repair", (), SETTINGS, preferred=at(2, 10).astimezone(UTC))

    assert starts(offered) == [at(2, 10)]


def test_a_taken_preferred_time_gives_the_two_nearest_free_ones() -> None:
    busy = [Busy(None, at(2, 10), at(2, 11))]
    offered = free_slots(EARLY, "tune_up", busy, SETTINGS, preferred=at(2, 10))

    assert starts(offered) == [at(2, 9), at(2, 11)]


@pytest.mark.parametrize(
    ("now", "monday", "offset"),
    [
        (datetime(2027, 3, 13, 14, tzinfo=NY), datetime(2027, 3, 15, 8, tzinfo=NY), -4),
        (datetime(2026, 10, 31, 14, tzinfo=NY), datetime(2026, 11, 2, 8, tzinfo=NY), -5),
    ],
)
def test_slots_stay_at_local_time_across_a_clock_change(
    now: datetime, monday: datetime, offset: int
) -> None:
    first = free_slots(now.astimezone(UTC), "repair", (), SETTINGS)[0]

    assert first.start == monday
    assert first.start.utcoffset() == timedelta(hours=offset)


@pytest.mark.parametrize("field", ["now", "preferred"])
def test_a_time_without_a_zone_is_rejected(field: str) -> None:
    times = {"now": EARLY, "preferred": at(2, 10)}
    times[field] = times[field].replace(tzinfo=None)

    with pytest.raises(ValueError, match="timezone"):
        free_slots(times["now"], "repair", (), SETTINGS, preferred=times["preferred"])
