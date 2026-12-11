import asyncio
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from booking_core.booking import NewVisit, Visit, VisitMismatch
from booking_core.clients import Property
from booking_core.jobber import JobberError
from booking_core.schedule import JobberSchedule
from booking_core.settings import load_settings
from booking_core.slots import Busy, Slot

SETTINGS = load_settings(Path(__file__).parents[2] / "settings.yaml")
NY = ZoneInfo("America/New_York")
START = datetime(2026, 12, 1, 10, tzinfo=NY)
END = datetime(2026, 12, 1, 11, 30, tzinfo=NY)
SLOT = Slot(START, END, "tech-A", "repair")
NOTES = "Booked by AI assistant. Issue: no heat"


def users(*ids: str, more: bool = False) -> dict:
    return {"nodes": [{"id": i} for i in ids], "pageInfo": {"hasNextPage": more}}


def item(kind: str = "Visit", *staff: str, **changes: object) -> dict:
    parent = "job" if kind == "Visit" else "request"
    return {
        "__typename": kind,
        "id": "item-1",
        "allDay": False,
        "startAt": "2026-12-01T15:00:00Z",
        "endAt": "2026-12-01T16:30:00Z",
        "assignedUsers": users(*staff),
        "instructions": NOTES,
        "property": {"id": "home-1"},
        parent: {"id": "parent-1"},
    } | changes


def listed(*items: dict) -> dict:
    page = {"endCursor": None, "hasNextPage": False}
    return {"scheduledItems": {"nodes": list(items), "pageInfo": page}}


def schedule(wire, *replies: dict) -> tuple[JobberSchedule, list[dict]]:
    jobber = wire(*replies)
    return JobberSchedule(jobber.client, SETTINGS), jobber.sent


def test_busy_asks_for_unassigned_items_too(wire) -> None:
    calendar, sent = schedule(wire, listed())

    asyncio.run(calendar.busy(START, END))

    assert sent[0]["variables"]["filter"] == {
        # Without ALL, Jobber answers with an empty list: everyone would look free.
        "schedulingAspects": ["ALL"],
        "occursWithin": {"startAt": START.isoformat(), "endAt": END.isoformat()},
    }
    assert "first:" in sent[0]["query"]


@pytest.mark.parametrize(
    ("node", "staff"),
    [
        (item("Visit", "tech-A"), ["tech-A"]),
        (item("Assessment", "tech-A", "tech-B"), ["tech-A", "tech-B"]),
        (item("Visit"), [None]),
        (item("Visit", assignedUsers=None), [None]),
        # More people than one page: block everyone rather than miss one.
        (item("Visit", assignedUsers=users("tech-A", more=True)), [None]),
        (item("Task", "tech-A"), []),
        (item("Visit", "tech-A", startAt=None, endAt=None), []),
    ],
)
def test_each_assigned_person_is_busy(wire, node: dict, staff: list) -> None:
    calendar, _ = schedule(wire, listed(node))

    busy = asyncio.run(calendar.busy(START, END))

    assert busy == [Busy(person, START, END) for person in staff]


@pytest.mark.parametrize(
    "changes",
    [
        {"allDay": True, "startAt": "2026-12-01T05:00:00Z", "endAt": "2026-12-02T04:59:59Z"},
        {"endAt": None},
    ],
)
def test_a_visit_with_no_fixed_hours_blocks_the_whole_day(wire, changes: dict) -> None:
    calendar, _ = schedule(wire, listed(item("Visit", "tech-A", **changes)))

    busy = asyncio.run(calendar.busy(START, END))

    midnight = datetime(2026, 12, 1, tzinfo=NY)
    assert busy == [Busy("tech-A", midnight, datetime(2026, 12, 2, tzinfo=NY))]


def test_a_property_comes_with_its_owner_and_zip(wire) -> None:
    node = {
        "id": "home-1",
        "client": {"id": "client-1"},
        "address": {"street": "12 Elm St", "postalCode": "10001"},
    }
    calendar, _ = schedule(wire, {"property": node})

    home = asyncio.run(calendar.get_property("home-1"))

    assert home == Property("home-1", "client-1", "12 Elm St", "10001")


@pytest.mark.parametrize(
    "reply",
    [
        {"property": None},
        {"errors": [{"message": "Variable $id of type EncodedId! was provided invalid value"}]},
    ],
)
def test_a_made_up_property_id_is_none(wire, reply: dict) -> None:
    calendar, _ = schedule(wire, reply)

    assert asyncio.run(calendar.get_property("made-up")) is None


@pytest.mark.parametrize("message", ["Something broke", "Argument 'first' has an invalid value"])
def test_another_jobber_error_is_not_hidden(wire, message: str) -> None:
    calendar, _ = schedule(wire, {"errors": [{"message": message}]})

    with pytest.raises(JobberError):
        asyncio.run(calendar.get_property("home-1"))


def test_find_visit_returns_our_visit_at_that_property_and_time(wire) -> None:
    calendar, _ = schedule(wire, listed(item("Visit", "tech-A")))

    visit = asyncio.run(calendar.find_visit("home-1", START, "job"))

    assert visit == Visit("parent-1", "item-1", "tech-A", START, END)


@pytest.mark.parametrize(
    "node",
    [
        item("Assessment", "tech-A"),
        item("Visit", "tech-A", property={"id": "home-2"}),
        item("Visit", "tech-A", startAt="2026-12-01T14:00:00Z"),
        item("Visit", "tech-A", instructions="Added by the office"),
        item("Visit", "tech-A", instructions=None),
    ],
)
def test_find_visit_ignores_anything_else(wire, node: dict) -> None:
    calendar, _ = schedule(wire, listed(node))

    assert asyncio.run(calendar.find_visit("home-1", START, "job")) is None


def made_job(**changes: object) -> dict:
    visit = item("Visit", "tech-A") | changes
    return {
        "jobCreate": {"job": {"id": "parent-1", "visits": {"nodes": [visit]}}, "userErrors": []}
    }


def test_a_job_is_created_with_one_assigned_visit(wire) -> None:
    calendar, sent = schedule(wire, made_job())

    visit = asyncio.run(calendar.create("job", NewVisit("client-1", "home-1", SLOT, NOTES)))

    assert visit == Visit("parent-1", "item-1", "tech-A", START, END)
    assert sent[0]["variables"]["input"] == {
        "propertyId": "home-1",
        "title": "Repair",
        "instructions": NOTES,
        "timeframe": {"startAt": "2026-12-01", "durationUnits": "DAYS", "durationValue": 1},
        "scheduling": {
            "createVisits": True,
            "notifyTeam": False,
            "assignedTo": ["tech-A"],
            "startTime": "10:00:00",
            "endTime": "11:30:00",
        },
        "invoicing": {"invoicingType": "FIXED_PRICE", "invoicingSchedule": "ON_COMPLETION"},
    }


def test_an_estimate_is_one_request_with_a_timed_assessment(wire) -> None:
    assessment = item("Assessment", "advisor")
    reply = {"request": {"id": "parent-1", "assessment": assessment}, "userErrors": []}
    calendar, sent = schedule(wire, {"requestCreate": reply})
    slot = Slot(START, END, "advisor", "estimate")

    visit = asyncio.run(calendar.create("assessment", NewVisit("client-1", "home-1", slot, NOTES)))

    assert visit == Visit("parent-1", "item-1", "advisor", START, END)
    when = {"date": "2026-12-01", "timezone": "America/New_York"}
    assert sent[0]["variables"]["input"] == {
        "clientId": "client-1",
        "propertyId": "home-1",
        "title": "Estimate",
        "assessment": {
            "instructions": NOTES,
            "schedule": {
                "notifyTeam": False,
                "teamMemberIdsToAssign": ["advisor"],
                "startAt": when | {"time": "10:00:00"},
                "endAt": when | {"time": "11:30:00"},
            },
        },
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"assignedUsers": users()},  # Jobber does this for an unknown user id, without an error
        {"startAt": "2026-12-01T18:00:00Z"},  # e.g. the account is in another time zone
        {"endAt": None},
    ],
)
def test_a_visit_made_differently_than_asked_is_an_error(wire, changes: dict) -> None:
    calendar, _ = schedule(wire, made_job(**changes))

    with pytest.raises(VisitMismatch, match="parent-1"):
        asyncio.run(calendar.create("job", NewVisit("client-1", "home-1", SLOT, NOTES)))


def test_upcoming_keeps_only_items_at_the_customers_properties(wire) -> None:
    calendar, _ = schedule(
        wire,
        listed(
            item("Visit"),
            item("Assessment", property={"id": "home-1"}),
            item("Visit", property={"id": "home-2"}),
            item("Visit", property=None),
        ),
    )

    found = asyncio.run(calendar.upcoming(["home-1"], START, END))

    assert [(visit.start, visit.kind) for visit in found] == [(START, "visit"), (START, "estimate")]


def test_removing_a_job_closes_it_and_destroys_its_visits(wire) -> None:
    calendar, sent = schedule(wire, {"jobClose": {"userErrors": []}})

    asyncio.run(calendar.remove("job", "parent-1"))

    assert "jobClose" in sent[0]["query"] and "DESTROY_ALL" in sent[0]["query"]
    assert sent[0]["variables"] == {"id": "parent-1"}


def test_removing_an_estimate_archives_its_request(wire) -> None:
    calendar, sent = schedule(wire, {"requestArchive": {"userErrors": []}})

    asyncio.run(calendar.remove("assessment", "parent-1"))

    assert "requestArchive" in sent[0]["query"]
    assert sent[0]["variables"] == {"id": "parent-1"}


def test_a_refused_removal_raises(wire) -> None:
    refusal = {"jobClose": {"userErrors": [{"message": "already closed", "path": ["jobId"]}]}}
    calendar, _ = schedule(wire, refusal)

    with pytest.raises(JobberError):
        asyncio.run(calendar.remove("job", "parent-1"))
