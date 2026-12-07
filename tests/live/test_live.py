"""Books one repair and one estimate in the Jobber account `make login` chose.

It writes real records, so it runs only on request: `make live`."""

import asyncio
import os
import secrets
from pathlib import Path

import httpx

from booking_core.booking import Bookings
from booking_core.clients import Clients
from booking_core.directory import JobberDirectory
from booking_core.jobber import App, JobberClient
from booking_core.schedule import JobberSchedule
from booking_core.settings import load_settings
from booking_core.slots import Busy, verify
from booking_core.store import Store

SETTINGS = load_settings(Path(__file__).parents[2] / "settings.yaml")
# A fictional number and a reserved domain: nothing can reach a real person.
CONTACT = {
    "first_name": "Live",
    "last_name": "Test",
    "phone": "212-555-0188",
    "email": "live-test@example.com",
    "street": "88 Live Test St",
    "zip_text": "10001",
}
USERS = "query { users(first: 50) { nodes { id name { full } } } }"


async def run(tmp_path: Path) -> None:
    app = App(os.environ["JOBBER_CLIENT_ID"], os.environ["JOBBER_CLIENT_SECRET"])
    store = Store(os.getenv("DB_PATH") or "app.db")  # the tokens live here
    key = secrets.token_bytes(32)
    lead = f"live-{secrets.token_hex(4)}"

    async with httpx.AsyncClient(timeout=30) as http:
        jobber = JobberClient(http, store, app, os.environ["JOBBER_API_VERSION"])

        # Before any write: the wrong account would not have these users.
        users = (await jobber.gql(USERS))["users"]["nodes"]
        names = {user["id"]: user["name"]["full"] for user in users}
        staff = SETTINGS.staff.techs + SETTINGS.staff.advisor
        assert set(staff) <= names.keys(), f"settings.yaml staff are not all in {names}"

        clients = Clients(JobberDirectory(jobber), store, SETTINGS)
        schedule = JobberSchedule(jobber, SETTINGS)
        bookings = Bookings(schedule, store, SETTINGS, key)
        client = await clients.find_or_create(lead, **CONTACT)
        assert client["ok"], client
        # At once, while Jobber's search may not show a new client yet.
        again = await clients.find_or_create(lead, **CONTACT)
        assert (again["client_id"], again["property_id"], again["is_new"]) == (
            client["client_id"],
            client["property_id"],
            False,
        )

        for visit_type, kind in (("repair", "job"), ("estimate", "assessment")):
            offer = await bookings.find_open_times(lead, visit_type, CONTACT["zip_text"])
            assert offer["ok"], offer
            token = offer["slots"][0]["slot_id"]
            slot = verify(token, lead, key, SETTINGS.local_now(), SETTINGS)
            ask = (lead, client["client_id"], client["property_id"], token, "Live test booking")
            book = bookings.book_visit if kind == "job" else bookings.book_estimate

            booked = await book(*ask)

            assert booked["ok"], booked
            assert await book(*ask) == booked, "a retry must not book again"
            visit = await schedule.find_visit(client["property_id"], slot.start, kind)
            assert visit and (visit.staff_id, visit.end) == (slot.staff_id, slot.end)
            taken = await schedule.busy(slot.start, slot.end)
            assert Busy(slot.staff_id, slot.start, slot.end) in taken
            # A server that lost its own record finds the visit in Jobber.
            forgetful = Bookings(schedule, Store(tmp_path / f"{kind}.db"), SETTINGS, key)
            found = await forgetful.audited_book(kind, *ask)
            assert found == booked, found
            minutes = (slot.end - slot.start).seconds // 60
            print(f"\n{visit_type}: {booked['label']}, {minutes} min, {names[slot.staff_id]}")


def test_one_repair_and_one_estimate_are_booked_and_found_again(tmp_path: Path) -> None:
    asyncio.run(run(tmp_path))
