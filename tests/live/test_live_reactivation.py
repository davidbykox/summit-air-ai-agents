"""Demo 2's three tools against the Jobber account `make login` chose.

It writes real records, so it runs only on request: `make live`. Its client has no email, so
nothing can be sent to anyone."""

import asyncio
import os
import secrets
from pathlib import Path

import httpx

from booking_core.booking import Bookings
from booking_core.clients import Clients
from booking_core.directory import JobberDirectory
from booking_core.jobber import App, JobberClient
from booking_core.quotes import JobberQuotes, QuoteDesk
from booking_core.schedule import JobberSchedule
from booking_core.settings import load_settings
from booking_core.slots import verify
from booking_core.store import CampaignContact, Store
from scripts.seed_reactivation import QUOTE, Quote, line_items

SETTINGS = load_settings(Path(__file__).parents[2] / "settings.yaml")
CONTACT = {
    "first_name": "Live",
    "last_name": "Reactivation",
    "phone": "212-555-0189",
    "email": None,
    "street": "89 Live Test St",
    "zip_text": "10001",
}
USERS = "query { users(first: 50) { nodes { id } } }"
ARCHIVE = """
mutation Archive($id: EncodedId!) { quoteArchive(id: $id) { userErrors { message path } } }"""
AFTER = """
query After($id: EncodedId!) {
  quote(id: $id) {
    quoteStatus amounts { total }
    notes(first: 10) { nodes { ... on QuoteNote { message } } }
  }
}"""


async def run(tmp_path: Path) -> None:
    app = App(os.environ["JOBBER_CLIENT_ID"], os.environ["JOBBER_CLIENT_SECRET"])
    tokens = Store(os.getenv("DB_PATH") or "app.db")
    store = Store(tmp_path / "app.db")  # its own campaign: the real one stays untouched
    key = secrets.token_bytes(32)
    lead = f"live-{secrets.token_hex(4)}"

    async with httpx.AsyncClient(timeout=30) as http:
        jobber = JobberClient(http, tokens, app, os.environ["JOBBER_API_VERSION"])

        # Before any write: the wrong account would not have these users.
        users = {user["id"] for user in (await jobber.gql(USERS))["users"]["nodes"]}
        assert set(SETTINGS.staff.techs + SETTINGS.staff.advisor) <= users

        schedule = JobberSchedule(jobber, SETTINGS)
        quotes = JobberQuotes(jobber, SETTINGS)
        bookings = Bookings(schedule, store, SETTINGS, key, quotes=quotes)
        desk = QuoteDesk(quotes, store, SETTINGS)
        client = await Clients(JobberDirectory(jobber), store, SETTINGS).find_or_create(
            lead, **CONTACT
        )
        assert client["ok"], client
        home = client["property_id"]

        async def make_quote(total: int) -> str:
            attributes = {
                "clientId": client["client_id"],
                "propertyId": home,
                "title": "AC replacement",
                "lineItems": line_items(Quote("AC replacement", total, 0)),
                "transitionQuoteTo": "AWAITING_RESPONSE",
            }
            made = await jobber.gql(QUOTE, {"attributes": attributes})
            quote_id = made["quoteCreate"]["quote"]["id"]
            store.save_campaign(
                CampaignContact(
                    lead,
                    client["client_id"],
                    quote_id,
                    "stale_quote",
                    total,
                    SETTINGS.local_now().isoformat(),
                )
            )
            return quote_id

        open_quote, closed_quote = await make_quote(6000), await make_quote(7000)

        read = await desk.get_quote(lead, open_quote)
        assert read["ok"], read
        assert (read["total"], read["open"], read["property_id"]) == (6000, True, home)
        assert len(read["line_items"]) == 3
        assert (await desk.get_quote(lead, "not-an-id"))["error"] == "BAD_INPUT"

        offer = await bookings.find_open_times(lead, "reconfirm", read["zip"])
        assert offer["ok"], offer
        token = offer["slots"][0]["slot_id"]
        slot = verify(token, lead, key, SETTINGS.local_now(), SETTINGS)
        assert slot.staff_id in SETTINGS.staff.advisor
        ask = (lead, client["client_id"], home, token)

        booked = await bookings.book_reconfirm_visit(*ask, open_quote, "Live test reconfirm")

        assert booked["ok"], booked
        other = offer["slots"][-1]["slot_id"]
        again = await bookings.book_reconfirm_visit(
            lead, client["client_id"], home, other, open_quote, "Live test reconfirm"
        )
        assert again == booked, "a second call must not book again"
        visit = await schedule.find_visit(home, slot.start, "assessment")
        assert visit and (visit.staff_id, visit.end) == (slot.staff_id, slot.end)
        notes = [
            node["instructions"]
            for node in await schedule.scheduled(slot.start, slot.end)
            if node["id"] == booked["assessment_id"]
        ]
        assert f"quote #{read['quote_number']}" in notes[0]

        await jobber.gql(ARCHIVE, {"id": closed_quote})
        refused = await bookings.book_reconfirm_visit(
            *ask, closed_quote, "Live test reconfirm"
        )
        assert refused == {"ok": False, "error": "QUOTE_CLOSED"}, refused

        assert await desk.close_lost(lead, "price", open_quote) == {"ok": True}
        assert await desk.close_lost(lead, "price", open_quote) == {"ok": True}
        after = (await jobber.gql(AFTER, {"id": open_quote}))["quote"]
        assert (after["quoteStatus"], after["amounts"]["total"]) == ("awaiting_response", 6000)
        messages = [node.get("message") for node in after["notes"]["nodes"]]
        assert messages.count("Lost (AI): price") == 1, messages
        # A past customer has no quote: the note goes on the client.
        past = f"live-{secrets.token_hex(4)}"
        store.save_campaign(
            CampaignContact(
                past, client["client_id"], "", "past_customer", 129, SETTINGS.local_now().isoformat()
            )
        )
        lost = await desk.close_lost(past, "timing", client_id=client["client_id"])
        assert lost == {"ok": True}, lost
        print(f"\nreconfirm: {booked['label']}, quote #{read['quote_number']}")


def test_the_reactivation_tools_work_against_jobber(tmp_path: Path) -> None:
    asyncio.run(run(tmp_path))
