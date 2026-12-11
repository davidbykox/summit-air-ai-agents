import asyncio
import re
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from booking_core.booking import Bookings, NewVisit, Visit, VisitMismatch
from booking_core.clients import Property
from booking_core.jobber import JobberUnavailable, JobberUserError
from booking_core.settings import VisitType, load_settings
from booking_core.slots import Busy, Slot, label, sign
from booking_core.store import Booking, Store

SETTINGS = load_settings(Path(__file__).parents[2] / "settings.yaml")
NY = ZoneInfo("America/New_York")
TECH_A, TECH_B = SETTINGS.staff.techs
ADVISOR = SETTINGS.staff.advisor[0]
KEY = b"k" * 32


def at(day: int, hour: int, minute: int = 0) -> datetime:
    """Local time in the week of Monday 30 November 2026; day 1 is that Monday."""
    return datetime(2026, 11, 30, hour, minute, tzinfo=NY) + timedelta(days=day - 1)


class FakeSchedule:
    """Jobber's calendar in memory."""

    def __init__(self, *busy: Busy) -> None:
        self.taken = list(busy)
        self.properties = {
            "home-A": Property("home-A", "client-A", "1 Elm St", "10001"),
            "home-B": Property("home-B", "client-B", "2 Elm St", "10002"),
            "far-A": Property("far-A", "client-A", "3 Far Rd", "90210"),
        }
        self.created: list[tuple[str, NewVisit, Visit]] = []
        self.lose_reply = False
        self.refuse = False
        self.mismatch = 0  # creates that Jobber makes differently than asked
        self.removed: list[tuple[str, str]] = []
        self.refuse_removal = False

    async def busy(self, start: datetime, end: datetime) -> list[Busy]:
        found = [block for block in self.taken if block.start < end and start < block.end]
        await asyncio.sleep(0)  # lets concurrent calls interleave
        return found

    async def get_property(self, property_id: str) -> Property | None:
        return self.properties.get(property_id)

    async def upcoming(self, property_ids: list[str], start: datetime, end: datetime) -> list:
        return []

    async def find_visit(self, property_id: str, start: datetime, kind: str) -> Visit | None:
        return next(
            (
                visit
                for made_kind, request, visit in self.created
                if (request.property_id, visit.start, made_kind) == (property_id, start, kind)
            ),
            None,
        )

    async def create(self, kind: str, request: NewVisit) -> Visit:
        await asyncio.sleep(0)
        if self.refuse:
            raise JobberUserError("input.title: is too long")
        if self.mismatch:
            self.mismatch -= 1
            raise VisitMismatch("job parent-9 was made at another time")
        slot = request.slot
        number = len(self.created) + 1
        visit = Visit(f"parent-{number}", f"item-{number}", slot.staff_id, slot.start, slot.end)
        self.created.append((kind, request, visit))
        self.taken.append(Busy(slot.staff_id, slot.start, slot.end))
        if self.lose_reply:
            self.lose_reply = False
            raise JobberUnavailable("timed out")
        return visit


    async def remove(self, kind: str, parent_id: str) -> None:
        if self.refuse_removal:
            raise JobberUserError("already closed")
        self.removed.append((kind, parent_id))
        # Its visit leaves the calendar.
        for _, _, visit in self.created:
            if visit.parent_id == parent_id:
                block = Busy(visit.staff_id, visit.start, visit.end)
                self.taken = [b for b in self.taken if b != block]


class Desk:
    """The booking rules wired to a fake calendar and a clock the test can move."""

    def __init__(self, tmp_path: Path, *busy: Busy) -> None:
        self.now = at(1, 5)
        self.schedule = FakeSchedule(*busy)
        self.store = Store(tmp_path / "app.db")
        self.bookings = Bookings(self.schedule, self.store, SETTINGS, KEY, lambda: self.now)

    def token(
        self,
        start: datetime = at(2, 10),
        staff: str = TECH_A,
        visit_type: VisitType = "repair",
        lead: str = "lead-A",
    ) -> str:
        length = timedelta(minutes=SETTINGS.visit_types[visit_type].minutes)
        slot = Slot(start, start + length, staff, visit_type)
        return sign(slot, lead, KEY, self.now, SETTINGS)

    def request(self, **changes: str) -> dict:
        lead = changes.get("lead_id", "lead-A")
        home = lead[-1]
        return {
            "lead_id": lead,
            "client_id": f"client-{home}",
            "property_id": f"home-{home}",
            "issue_summary": "AC is blowing warm air",
        } | changes

    def book(self, slot_id: str, **changes: str) -> dict:
        return asyncio.run(self.bookings.book_visit(slot_id=slot_id, **self.request(**changes)))

    def estimate(self, slot_id: str, **changes: str) -> dict:
        return asyncio.run(self.bookings.book_estimate(slot_id=slot_id, **self.request(**changes)))

    def times(self, visit_type: str = "repair", **changes: object) -> dict:
        asked = {"lead_id": "lead-A", "visit_type": visit_type, "zip_text": "10001"} | changes
        return asyncio.run(self.bookings.find_open_times(**asked))


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def test_a_time_label_reads_naturally() -> None:
    assert label(at(2, 8)) == "Tuesday, December 1 at 8:00 AM"
    assert label(at(2, 14, 30)) == "Tuesday, December 1 at 2:30 PM"
    assert label(at(2, 12)) == "Tuesday, December 1 at 12:00 PM"


def test_an_offer_carries_the_local_start_to_ask_for_it_by(desk: Desk) -> None:
    offered = desk.times()["slots"]

    assert [slot["start"] for slot in offered] == ["2026-11-30T08:00", "2026-12-01T08:00"]


def test_an_offered_time_can_be_booked(desk: Desk) -> None:
    offered = desk.times()["slots"]

    reply = desk.book(offered[0]["slot_id"])

    assert [slot["label"] for slot in offered] == [label(at(1, 8)), label(at(2, 8))]
    assert reply == {
        "ok": True,
        "job_id": "parent-1",
        "visit_id": "item-1",
        "start": at(1, 8).isoformat(),
        "label": label(at(1, 8)),
    }
    kind, request, visit = desk.schedule.created[0]
    assert (kind, visit.staff_id, visit.end) == ("job", TECH_A, at(1, 9, 30))
    assert "Booked by AI assistant" in request.notes
    assert "AC is blowing warm air" in request.notes


def test_an_estimate_goes_to_the_advisor_as_an_assessment(desk: Desk) -> None:
    reply = desk.estimate(desk.times("estimate")["slots"][0]["slot_id"])

    assert (reply["request_id"], reply["assessment_id"]) == ("parent-1", "item-1")
    kind, _, visit = desk.schedule.created[0]
    assert (kind, visit.staff_id) == ("assessment", ADVISOR)
    assert visit.end - visit.start == timedelta(hours=2)


@pytest.mark.parametrize("preferred", ["2026-12-01T10:00", "2026-12-01T15:00:00Z"])
def test_a_preferred_time_is_read_as_company_time_unless_it_says_otherwise(
    desk: Desk, preferred: str
) -> None:
    slots = desk.times(preferred_start=preferred)["slots"]

    assert [slot["label"] for slot in slots] == [label(at(2, 10))]


def test_a_taken_preferred_time_gets_two_other_times(tmp_path: Path) -> None:
    desk = Desk(tmp_path, Busy(None, at(2, 10), at(2, 12)))

    slots = desk.times(preferred_start="2026-12-01T10:00")["slots"]

    assert len(slots) == 2
    assert label(at(2, 10)) not in [slot["label"] for slot in slots]


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"lead_id": ""}, "BAD_INPUT"),
        ({"visit_type": "install"}, "BAD_INPUT"),
        ({"zip_text": "abc"}, "BAD_INPUT"),
        ({"preferred_start": "tuesday at ten"}, "BAD_INPUT"),
        ({"zip_text": "90210"}, "OUT_OF_AREA"),
    ],
)
def test_times_are_refused_for_bad_input(desk: Desk, changes: dict, error: str) -> None:
    assert desk.times(**changes)["error"] == error


def test_a_full_week_has_no_slots(tmp_path: Path) -> None:
    desk = Desk(tmp_path, Busy(None, at(1, 0), at(15, 0)))

    assert desk.times() == {"ok": False, "error": "NO_SLOTS"}


@pytest.mark.parametrize("summary", ["I smell gas near the furnace", "CO alarm went off"])
def test_gas_or_co_wording_never_reaches_the_calendar(desk: Desk, summary: str) -> None:
    reply = desk.book(desk.token(), issue_summary=summary)

    assert reply["error"] == "SAFETY_BLOCK"
    assert reply["safety_message"] == SETTINGS.safety_message
    assert desk.schedule.created == []


@pytest.mark.parametrize(
    "changes",
    [
        {"slot_id": "made-up"},
        {"lead_id": "lead-B"},  # a slot offered to lead A
        {"client_id": "client-B"},  # someone else's client
        {"property_id": "home-B"},  # someone else's home
        {"property_id": "nowhere"},
        {"issue_summary": "  "},
    ],
)
def test_a_booking_with_bad_input_is_refused(desk: Desk, changes: dict) -> None:
    reply = desk.book(**{"slot_id": desk.token()} | changes)

    assert reply["error"] == "BAD_INPUT"
    assert desk.schedule.created == []


def test_a_property_outside_the_area_is_refused(desk: Desk) -> None:
    assert desk.book(desk.token(), property_id="far-A")["error"] == "OUT_OF_AREA"


def test_each_tool_books_only_its_own_visit_types(desk: Desk) -> None:
    estimate = desk.token(staff=ADVISOR, visit_type="estimate")

    assert desk.book(estimate)["error"] == "BAD_INPUT"
    assert desk.estimate(desk.token())["error"] == "BAD_INPUT"
    assert desk.schedule.created == []


def test_an_old_slot_has_expired(desk: Desk) -> None:
    slot_id = desk.token()
    desk.now += timedelta(minutes=SETTINGS.slot_token_ttl_minutes)

    assert desk.book(slot_id)["error"] == "SLOT_EXPIRED"
    assert desk.schedule.created == []


def test_a_slot_taken_since_the_offer_comes_back_with_two_others(desk: Desk) -> None:
    slot_id = desk.token()
    desk.schedule.taken.append(Busy(None, at(2, 10), at(2, 11)))

    reply = desk.book(slot_id)

    assert reply["error"] == "SLOT_TAKEN"
    assert len(reply["alternatives"]) == 2
    assert desk.schedule.created == []
    assert desk.book(reply["alternatives"][0]["slot_id"])["ok"] is True


def test_the_same_time_with_another_tech_is_offered_when_one_is_taken(desk: Desk) -> None:
    slot_id = desk.token()
    desk.schedule.taken.append(Busy(TECH_A, at(2, 10), at(2, 11)))

    alternatives = desk.book(slot_id)["alternatives"]

    assert label(at(2, 10)) in [slot["label"] for slot in alternatives]
    assert len(alternatives) == 2


def test_booking_the_same_slot_twice_makes_one_job(desk: Desk) -> None:
    slot_id = desk.token()
    first = desk.book(slot_id)
    desk.now += timedelta(hours=1)  # the retry may come after the token expired

    assert desk.book(slot_id) == first
    assert desk.book(desk.token()) == first  # a newer token for the same slot
    assert len(desk.schedule.created) == 1


def test_a_retry_after_a_lost_reply_returns_the_visit_jobber_already_made(desk: Desk) -> None:
    desk.schedule.lose_reply = True
    slot_id = desk.token()

    assert desk.book(slot_id) == {"ok": False, "error": "UPSTREAM_DOWN"}
    desk.now += timedelta(hours=1)
    reply = desk.book(slot_id)

    assert (reply["ok"], reply["visit_id"]) == (True, "item-1")
    assert len(desk.schedule.created) == 1
    assert desk.store.booking_by_item("item-1").lead_id == "lead-A"


@pytest.mark.parametrize(
    "wrong", [{"staff_id": ""}, {"end": at(2, 11)}], ids=["nobody assigned", "wrong length"]
)
def test_a_retry_does_not_confirm_a_visit_made_wrong(desk: Desk, wrong: dict) -> None:
    desk.schedule.lose_reply = True
    slot_id = desk.token()
    desk.book(slot_id)
    kind, request, visit = desk.schedule.created[0]
    desk.schedule.created[0] = (kind, request, replace(visit, **wrong))

    reply = desk.book(slot_id)

    assert reply == {"ok": False, "error": "UPSTREAM_DOWN"}
    assert desk.store.booking_by_item("item-1") is None
    assert len(desk.schedule.created) == 1


def test_after_a_visit_made_wrong_nothing_more_is_created(desk: Desk) -> None:
    desk.schedule.mismatch = 1
    desk.book(desk.token())

    replies = [desk.book(desk.token()), desk.book(desk.token(at(3, 10)))]

    assert replies == [{"ok": False, "error": "UPSTREAM_DOWN"}] * 2
    assert desk.schedule.created == []
    assert "parent-9" in desk.store.audit_rows()[0]["decision"]


def test_a_new_token_for_another_tech_does_not_book_the_same_home_twice(desk: Desk) -> None:
    desk.book(desk.token())

    reply = desk.book(desk.token(staff=TECH_B))

    assert reply["visit_id"] == "item-1"
    assert len(desk.schedule.created) == 1


def test_two_retries_at_once_make_one_job(desk: Desk) -> None:
    call = {"slot_id": desk.token()} | desk.request()

    async def twice() -> list[dict]:
        return await asyncio.gather(
            desk.bookings.book_visit(**call), desk.bookings.book_visit(**call)
        )

    first, second = asyncio.run(twice())

    assert first == second
    assert len(desk.schedule.created) == 1


@pytest.mark.parametrize("second_tech", [TECH_A, TECH_B])
def test_two_leads_at_once_cannot_both_take_the_time(desk: Desk, second_tech: str) -> None:
    # Tech B at 08:00 is idle, but one tech must stay free for the emergency block.
    one = {"slot_id": desk.token(at(2, 8))} | desk.request()
    two = {"slot_id": desk.token(at(2, 8), second_tech, lead="lead-B")} | desk.request(
        lead_id="lead-B"
    )

    async def both() -> list[dict]:
        return await asyncio.gather(
            desk.bookings.book_visit(**one), desk.bookings.book_visit(**two)
        )

    replies = asyncio.run(both())

    assert sorted(reply.get("error", "ok") for reply in replies) == ["SLOT_TAKEN", "ok"]
    assert len(desk.schedule.created) == 1


def test_a_refused_job_is_reported_and_not_recorded(desk: Desk) -> None:
    desk.schedule.refuse = True

    assert desk.book(desk.token()) == {"ok": False, "error": "UPSTREAM_DOWN"}
    assert desk.store.booking_by_item("item-1") is None
    assert "too long" in desk.store.audit_rows()[0]["decision"]


def test_every_call_leaves_one_audit_row_with_its_reason(desk: Desk) -> None:
    desk.book(desk.token(), issue_summary="gas leak, call 212-555-0147")

    rows = desk.store.audit_rows()
    assert len(rows) == 1
    assert (rows[0]["tool"], rows[0]["error"]) == ("book_visit", "SAFETY_BLOCK")
    assert "gas leak" in rows[0]["decision"]
    assert "555-0147" not in rows[0]["args_redacted"]


def test_a_lost_reply_followed_by_another_time_still_makes_one_job(desk: Desk) -> None:
    desk.schedule.lose_reply = True
    desk.book(desk.token())

    reply = desk.book(desk.token(at(3, 10)))

    assert (reply["ok"], reply["start"]) == (True, at(2, 10).isoformat())
    assert len(desk.schedule.created) == 1


def test_after_a_refused_job_another_time_can_be_booked(desk: Desk) -> None:
    desk.schedule.refuse = True
    desk.book(desk.token())
    desk.schedule.refuse = False

    assert desk.book(desk.token(at(3, 10)))["start"] == at(3, 10).isoformat()


def test_a_second_visit_after_a_confirmed_one_is_not_swallowed(desk: Desk) -> None:
    desk.book(desk.token())

    assert desk.book(desk.token(at(3, 10)))["visit_id"] == "item-2"


def test_the_propertys_own_street_stays_out_of_the_log(desk: Desk) -> None:
    desk.schedule.properties["home-A"] = Property("home-A", "client-A", "42 Elmwood", "10001")

    desk.book(desk.token(), issue_summary="No cooling at 42 Elmwood since noon")

    row = desk.store.audit_rows()[0]
    assert "Elmwood" not in row["args_redacted"]
    assert "since noon" in row["args_redacted"]


@pytest.mark.parametrize(
    "changes",
    [{"preferred_start": "212\xa0555\xa00147"}, {"visit_type": "212\xa0555\xa00147"}],
)
def test_unreadable_input_is_not_copied_into_the_reason(desk: Desk, changes: dict) -> None:
    desk.times(**changes)

    assert "0147" not in desk.store.audit_rows()[0]["decision"]


def floored(tmp_path: Path, floor: datetime | None) -> tuple[Bookings, FakeSchedule]:
    schedule, store = FakeSchedule(), Store(tmp_path / "app.db")
    clock, search_from = lambda: at(1, 5), lambda: floor
    return Bookings(schedule, store, SETTINGS, KEY, clock, search_from), schedule


@pytest.mark.parametrize(("floor", "first_day"), [(at(8, 0), 8), (at(-6, 0), 1), (None, 1)])
def test_times_are_searched_from_the_later_of_now_and_the_demo_week(
    tmp_path: Path, floor: datetime | None, first_day: int
) -> None:
    bookings, _ = floored(tmp_path, floor)

    reply = asyncio.run(bookings.find_open_times("lead-A", "repair", "10001"))

    assert reply["slots"][0]["label"] == label(at(first_day, 8))


def test_a_demo_week_slot_taken_since_the_offer_gets_others_in_that_week(tmp_path: Path) -> None:
    bookings, schedule = floored(tmp_path, at(15, 0))
    offered = asyncio.run(bookings.find_open_times("lead-A", "repair", "10001"))["slots"]
    schedule.taken.append(Busy(None, at(15, 8), at(15, 9, 30)))

    reply = asyncio.run(
        bookings.book_visit("lead-A", "client-A", "home-A", offered[0]["slot_id"], "No cooling")
    )

    assert reply["error"] == "SLOT_TAKEN"
    assert [slot["label"] for slot in reply["alternatives"]] == [
        label(at(15, 10)),  # 9:30 would leave the 8-10 emergency block uncovered
        label(at(15, 10, 30)),
    ]


def test_a_reconfirm_slot_cannot_be_booked_as_a_plain_estimate(desk: Desk) -> None:
    # It is an advisor assessment too, but it needs the quote checks.
    token = desk.token(staff=ADVISOR, visit_type="reconfirm")

    reply = desk.estimate(token)

    assert reply == {"ok": False, "error": "BAD_INPUT"}
    assert desk.schedule.created == []



def saved(desk: Desk) -> Booking:
    (booking,) = desk.store.demo_bookings()
    return booking


def test_a_booking_keeps_its_summary_without_phone_street_or_email(desk: Desk) -> None:
    summary = "no heat, call 212-555-0163 at 1 Elm St, sam@example.com"
    desk.book(desk.times()["slots"][0]["slot_id"], issue_summary=summary)

    kept = saved(desk).summary
    assert kept.startswith("no heat")
    assert "Elm" not in kept and "sam@" not in kept
    assert not re.search(r"\d{5,}", kept)


def test_a_booking_keeps_its_property(desk: Desk) -> None:
    desk.book(desk.times()["slots"][0]["slot_id"])

    assert saved(desk).property_id == "home-A"


def test_a_booking_keeps_the_callers_hash(desk: Desk) -> None:
    desk.store.remember_call("lead-A", "h1", "2026-11-30T05:00:00", "2000-01-01T00:00:00")
    desk.book(desk.times()["slots"][0]["slot_id"])
    assert saved(desk).caller == "h1"


def test_a_booking_without_a_call_mapping_has_no_caller(desk: Desk) -> None:
    desk.book(desk.times()["slots"][0]["slot_id"])

    assert saved(desk).caller == ""
