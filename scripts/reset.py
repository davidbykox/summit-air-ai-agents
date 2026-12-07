"""`make reset`: puts Jobber and GHL back to the demo's starting state, in a fresh week."""

import asyncio
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import httpx

from booking_core.booking import Schedule
from booking_core.clients import Clients
from booking_core.directory import JobberDirectory
from booking_core.jobber import JobberClient, JobberError
from booking_core.schedule import JobberSchedule
from booking_core.settings import Settings
from booking_core.store import Store
from scripts.demo_state import DemoState, load_demo_state, save_demo_state
from scripts.ghl import Ghl, GhlError
from scripts.jobber_cleanup import cleanup
from scripts.seed import DEMO_BUSY, returning_customer, seed
from server import JOBBER_TIMEOUT, SETTINGS_PATH, load_config, load_settings, required

WEEKS_SEARCHED = 52


@dataclass(frozen=True)
class Report:
    state: DemoState
    archived: int  # bookings
    refused: list[str]
    deleted: int  # GHL contacts


async def pick_week(calendar: Schedule, settings: Settings, after: date) -> date:
    """The first Monday after the date whose week has nothing on Jobber's calendar."""
    monday = after + timedelta(days=7 - after.weekday())
    midnight = time(tzinfo=settings.tz)
    for _ in range(WEEKS_SEARCHED):
        week = (monday, monday + timedelta(days=7))
        if not await calendar.busy(*(datetime.combine(day, midnight) for day in week)):
            return monday
        monday = week[1]
    raise RuntimeError(f"no empty week in the {WEEKS_SEARCHED} after {after}")


def demo_notes(monday: date) -> list[str]:
    """What the presenter types in the taken-time and returning-customer scenes."""
    offset, start, _, _ = DEMO_BUSY[1]  # the "taken time" one
    taken = datetime.combine(monday + timedelta(days=offset), start)
    rita = returning_customer(monday)
    name = f"{rita['first_name']} {rita['last_name']}"
    return [
        f"Taken time: {taken:%A, %B %d at %I:%M %p}",
        f"Returning customer: {name}, {rita['phone']}, {rita['email']}",
    ]


async def reset(
    jobber: JobberClient,
    calendar: Schedule,
    clients: Clients,
    ghl: Ghl,
    store: Store,
    settings: Settings,
    state_path: Path,
    today: date,
) -> Report:
    # First, so a bad GHL token stops the run before Jobber is touched.
    contacts = await ghl.all_contacts()
    before = load_demo_state(state_path)
    week = await pick_week(calendar, settings, max(today, before.week) if before else today)
    bookings = store.demo_bookings()
    refused = await cleanup(jobber, bookings, before.busy_jobs if before else ())
    state = DemoState(week=week, busy_jobs=await seed(calendar, clients, settings, week))
    save_demo_state(state_path, state)
    for contact in contacts:
        await ghl.delete_contact(contact["id"])
    # Last: until now this was the record of what to archive.
    store.clear_demo()
    return Report(state, len(bookings), refused, len(contacts))


async def main() -> None:
    config = load_config(os.environ)
    token, location = (required(os.environ, name) for name in ("GHL_API_TOKEN", "GHL_LOCATION_ID"))
    settings = load_settings(SETTINGS_PATH)
    store = Store(config.db_path)
    async with httpx.AsyncClient(timeout=JOBBER_TIMEOUT) as http:
        jobber = JobberClient(http, store, config.jobber, config.jobber_api_version)
        report = await reset(
            jobber,
            JobberSchedule(jobber, settings),
            Clients(JobberDirectory(jobber), store, settings),
            Ghl(http, token, location),
            store,
            settings,
            config.demo_state_path,
            settings.local_now().date(),
        )
    print(f"Demo week: {report.state.week:%A, %B %d, %Y}")
    for note in demo_notes(report.state.week):
        print(note)
    print(f"Archived bookings: {report.archived}")
    print(f"Seeded busy visits: {len(report.state.busy_jobs)}")
    print(f"Deleted GHL contacts: {report.deleted}")
    for line in report.refused:
        print(f"Jobber refused, check by hand: {line}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (ValueError, RuntimeError, JobberError, GhlError) as error:
        sys.exit(f"reset failed: {error}")
