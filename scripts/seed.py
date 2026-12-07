"""Fills part of the demo week, so some times are taken. Run by `make reset`."""

from datetime import date, datetime, time, timedelta

from booking_core.booking import NewVisit, Schedule
from booking_core.clients import Clients
from booking_core.settings import Settings
from booking_core.slots import Slot

# (days after Monday, local start, minutes, staff group). Everyone in the group is busy.
DEMO_BUSY = (
    (0, time(10), 60, "techs"),
    (1, time(10), 120, "techs"),  # the "taken time" scenario asks for this one
    (2, time(10), 120, "advisor"),
)
# Fictional: 555-01XX numbers and a reserved mail domain reach nobody.
BUSY_CLIENT = {
    "first_name": "Demo",
    "last_name": "Busy",
    "phone": "212-555-0100",
    "email": "demo-busy@example.com",
    "street": "1 Demo Busy St",
}


def busy_slots(monday: date, settings: Settings) -> list[Slot]:
    slots = []
    for offset, start_time, minutes, group in DEMO_BUSY:
        start = datetime.combine(monday + timedelta(days=offset), start_time, tzinfo=settings.tz)
        end = start + timedelta(minutes=minutes)
        # The visit type only gives the Jobber job its title.
        slots += [Slot(start, end, staff, "repair") for staff in getattr(settings.staff, group)]
    return slots


def returning_customer(monday: date) -> dict[str, str]:
    """A client already in Jobber. New each week: the last one gets booked, then archived."""
    week = monday.isocalendar().week
    return {
        "first_name": "Rita",
        "last_name": "Return",
        "phone": f"646-555-01{week:02d}",
        "email": f"returning-{week}@example.com",
        "street": "7 Return Rd",
    }


async def seed(
    calendar: Schedule, clients: Clients, settings: Settings, monday: date
) -> tuple[str, ...]:
    """Creates the busy visits and the returning customer. Returns the busy job ids."""
    homes = []
    for person in (BUSY_CLIENT, returning_customer(monday)):
        reply = await clients.find_or_create(
            "demo-seed", **person, zip_text=settings.service_zips[0]
        )
        if not reply["ok"]:
            raise RuntimeError(f"seeding {person['last_name']} failed: {reply['error']}")
        homes.append(reply)
    busy = homes[0]

    jobs = []
    for slot in busy_slots(monday, settings):
        request = NewVisit(busy["client_id"], busy["property_id"], slot, "Demo busy time")
        jobs.append((await calendar.create("job", request)).parent_id)
    return tuple(jobs)
