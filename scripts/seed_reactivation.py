"""`make seed-reactivation`: Demo 2's fake quotes and past customers, loaded into Jobber once.

Safe to run again: it adds only what a client is still missing. Operations confirmed against
the API schema, version 2026-09-25."""

import asyncio
import os
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import httpx

from booking_core.clients import Client, to_e164
from booking_core.directory import CLIENT_FIELDS, JobberDirectory
from booking_core.jobber import JobberClient, JobberError
from booking_core.settings import Settings
from booking_core.store import Store
from scripts.run_scenarios import alias
from server import JOBBER_TIMEOUT, SETTINGS_PATH, load_config, load_settings, required

DNC_TAG = "do-not-contact"
PAST_TITLE = "Seasonal tune-up"
UPCOMING_TITLE = "Scheduled visit"
UPCOMING_AFTER = 120  # days: far enough to leave the demo weeks free
AREA_CODE = 305  # not one Demo 1 uses; 555-01XX numbers reach nobody
# $180,000 in all.
AMOUNTS = (4200, 4800, 5400, 6100, 6800, 7300, 7900, 8200, 8600, 8900,
           9100, 9400, 9800, 10300, 10800, 10200, 12100, 11900, 13500, 14700)  # fmt: skip
FIRST = ("Alex", "Blair", "Casey", "Devon", "Emery", "Finley", "Gray", "Harper", "Indy", "Jordan")
LAST = ("Archer", "Bennett", "Calder", "Dalton", "Ellis", "Foster", "Garner", "Hollis", "Ibarra")
STREETS = ("Maple St", "Cedar Ave", "Walnut Rd", "Chestnut Dr", "Spruce Ln", "Willow Ct")
QUOTE_TITLES = ("AC replacement", "Furnace replacement")
LABOUR, DISPOSAL = 1500, 250

CREATE = f"""
mutation Create($input: ClientCreateInput!) {{
  clientCreate(input: $input) {{ client {{ {CLIENT_FIELDS} }} userErrors {{ message path }} }}
}}"""
SEEDED = """
query Seeded($id: EncodedId!) {
  client(id: $id) {
    tags(first: 20) { nodes { label } }
    quotes(first: 10) { nodes { id title quoteStatus sentAt } }
    jobs(first: 10) { nodes { id title completedAt visits(first: 5) { nodes { id isComplete } } } }
  }
}"""
TAG = """
mutation Tag($id: EncodedId!, $tags: [String!]) {
  clientEdit(clientId: $id, input: { tagsToAdd: $tags }) { userErrors { message path } }
}"""
QUOTE = """
mutation Quote($attributes: QuoteCreateAttributes!) {
  quoteCreate(attributes: $attributes) { quote { id } userErrors { message path } }
}"""
BACKDATE = """
mutation Backdate($id: EncodedId!, $sentAt: ISO8601DateTime!) {
  quoteEdit(quoteId: $id, attributes: { sentAt: $sentAt }) { userErrors { message path } }
}"""
JOB = """
mutation Job($input: JobCreateAttributes!) {
  jobCreate(input: $input) {
    job { id title completedAt visits(first: 5) { nodes { id isComplete } } }
    userErrors { message path }
  }
}"""
COMPLETE = """
mutation Complete($id: EncodedId!, $completedAt: ISO8601DateTime!) {
  visitComplete(visitId: $id, input: { completedAt: $completedAt }) {
    userErrors { message path }
  }
}"""
CLOSE = """
mutation Close($id: EncodedId!, $completedOn: ISO8601Date!) {
  jobClose(jobId: $id, input: {
    modifyIncompleteVisitsBy: COMPLETE_PAST_DESTROY_FUTURE, completedOn: $completedOn
  }) { userErrors { message path } }
}"""
USERS = "query Users { users(first: 50) { nodes { id } } }"


@dataclass(frozen=True)
class Quote:
    title: str
    total: int
    days_ago: int  # since it was sent


@dataclass(frozen=True)
class Person:
    key: str  # q = stale quote, p = past customer, x = someone a skip rule must catch
    first_name: str
    last_name: str
    email: str | None
    phone: str
    street: str
    zip_code: str
    quote: Quote | None = None
    completed_days_ago: int | None = None  # the last finished job
    upcoming: bool = False
    do_not_contact: bool = False


def stale_quote(n: int) -> Quote:
    return Quote(QUOTE_TITLES[n % 2], AMOUNTS[n], 35 + 6 * n)


def past_age(n: int) -> int:
    return 330 + 6 * n  # about 11 to 23 months


def plan(inbox: str, settings: Settings) -> list[Person]:
    """Everyone the demo needs. The same list on every run."""
    wanted: list[tuple[str, dict]] = []
    wanted += [(f"q{n + 1:02d}", {"quote": stale_quote(n)}) for n in range(len(AMOUNTS))]
    wanted[0][1]["completed_days_ago"] = past_age(30)  # on both lists
    wanted += [(f"p{n + 1:02d}", {"completed_days_ago": past_age(n)}) for n in range(60)]
    skipped = [
        {"quote": stale_quote(3), "do_not_contact": True},
        {"quote": stale_quote(6), "do_not_contact": True},
        {"completed_days_ago": past_age(10), "do_not_contact": True},
        {"completed_days_ago": past_age(40), "do_not_contact": True},
        {"quote": stale_quote(8), "upcoming": True},
        {"completed_days_ago": past_age(20), "upcoming": True},
        {"completed_days_ago": past_age(50), "upcoming": True},
        {"completed_days_ago": past_age(25), "quote": Quote(QUOTE_TITLES[0], 6400, 10)},
        {"completed_days_ago": past_age(35), "email": None},
    ]
    wanted += [(f"x{n + 1:02d}", extra) for n, extra in enumerate(skipped)]

    people = []
    for index, (key, details) in enumerate(wanted):
        contact = {
            "first_name": FIRST[index % len(FIRST)],
            "last_name": LAST[index % len(LAST)],  # 10 and 9: no full name repeats in 90
            "email": alias(inbox, key, "react"),
            "phone": f"{AREA_CODE}-555-01{index:02d}",
            "street": f"{100 + index} {STREETS[index % len(STREETS)]}",
            "zip_code": settings.service_zips[index % len(settings.service_zips)],
        }
        people.append(Person(key, **(contact | details)))
    return people


def line_items(quote: Quote) -> list[dict]:
    parts = (
        ("Equipment", quote.total - LABOUR - DISPOSAL),
        ("Installation labor", LABOUR),
        ("Removal and disposal of the old unit", DISPOSAL),
    )
    return [
        {"name": name, "quantity": 1, "unitPrice": price, "saveToProductsAndServices": False}
        for name, price in parts
    ]


class Seeder:
    def __init__(self, jobber: JobberClient, settings: Settings, today: date) -> None:
        self.jobber = jobber
        self.directory = JobberDirectory(jobber)
        self.settings = settings
        self.today = today
        self.added: Counter[str] = Counter()

    async def find(self, person: Person) -> Client | None:
        """Search lags a few seconds behind a create: wait before repeating a broken run."""
        number = to_e164(person.phone)
        for client in await self.directory.search(person.email or number):
            if person.email:
                if any(e.strip().lower() == person.email.lower() for e in client.emails):
                    return client
            elif any(to_e164(p) == number for p in client.phones):
                return client
        return None

    async def create(self, person: Person) -> Client:
        email = [{"address": person.email, "primary": True}] if person.email else []
        details = {
            "firstName": person.first_name,
            "lastName": person.last_name,
            "phones": [{"number": to_e164(person.phone), "primary": True}],
            "emails": email,
            "properties": [
                {"address": {"street1": person.street, "postalCode": person.zip_code}}
            ],
            # Jobber must not message anyone: only the campaign does.
            "receivesReminders": False,
            "receivesFollowUps": False,
            "receivesQuoteFollowUps": False,
            "receivesInvoiceFollowUps": False,
            "receivesReviewRequests": False,
        }
        data = await self.jobber.gql(CREATE, {"input": details})
        self.added["clients"] += 1
        return await self.directory.to_client(data["clientCreate"]["client"])

    def noon(self, day: date) -> str:
        return datetime.combine(day, time(12), tzinfo=self.settings.tz).isoformat()

    async def person(self, person: Person) -> None:
        client = await self.find(person) or await self.create(person)
        found = (await self.jobber.gql(SEEDED, {"id": client.id}))["client"]
        if person.do_not_contact and DNC_TAG not in {t["label"] for t in found["tags"]["nodes"]}:
            await self.jobber.gql(TAG, {"id": client.id, "tags": [DNC_TAG]})
            self.added["tags"] += 1
        home = client.properties[0].id
        if person.quote:
            await self.quote(client.id, home, person.quote, found["quotes"]["nodes"])
        jobs = {job["title"]: job for job in found["jobs"]["nodes"]}
        if person.completed_days_ago:
            day = self.today - timedelta(days=person.completed_days_ago)
            job = jobs.get(PAST_TITLE) or await self.job(home, PAST_TITLE, day)
            await self.finish(job, day)
        if person.upcoming and UPCOMING_TITLE not in jobs:
            await self.job(home, UPCOMING_TITLE, self.today + timedelta(days=UPCOMING_AFTER))

    async def quote(
        self, client_id: str, home: str, wanted: Quote, existing: Sequence[dict]
    ) -> None:
        made = next((q for q in existing if q["title"] == wanted.title), None)
        if made is None:
            attributes = {
                "clientId": client_id,
                "propertyId": home,
                "title": wanted.title,
                "lineItems": line_items(wanted),
                "transitionQuoteTo": "AWAITING_RESPONSE",
            }
            data = await self.jobber.gql(QUOTE, {"attributes": attributes})
            self.added["quotes"] += 1
            made = data["quoteCreate"]["quote"] | {
                "quoteStatus": "awaiting_response",
                "sentAt": None,
            }
        if made["quoteStatus"] != "awaiting_response":
            return  # approved or archived since: leave it as it is
        day = self.today - timedelta(days=wanted.days_ago)
        sent = made["sentAt"]
        if sent and datetime.fromisoformat(sent).astimezone(self.settings.tz).date() <= day:
            return
        await self.jobber.gql(BACKDATE, {"id": made["id"], "sentAt": self.noon(day)})

    async def job(self, home: str, title: str, day: date) -> dict:
        upcoming = day > self.today
        scheduling: dict[str, object] = {"createVisits": True, "notifyTeam": False}
        # One tech and one hour: an unassigned visit would block everyone all day.
        scheduling["assignedTo"] = [self.settings.staff.techs[0]]
        if upcoming:
            scheduling |= {"startTime": "10:00:00", "endTime": "11:00:00"}
        details = {
            "propertyId": home,
            "title": title,
            "timeframe": {
                "startAt": day.isoformat(),
                "durationUnits": "DAYS",
                "durationValue": 1,
            },
            "scheduling": scheduling,
            "invoicing": {"invoicingType": "FIXED_PRICE", "invoicingSchedule": "ON_COMPLETION"},
        }
        data = await self.jobber.gql(JOB, {"input": details})
        self.added["jobs"] += 1
        return data["jobCreate"]["job"]

    async def finish(self, job: dict, day: date) -> None:
        if job["completedAt"]:
            return
        for visit in job["visits"]["nodes"]:
            if not visit["isComplete"]:
                await self.jobber.gql(COMPLETE, {"id": visit["id"], "completedAt": self.noon(day)})
        await self.jobber.gql(CLOSE, {"id": job["id"], "completedOn": day.isoformat()})


async def seed_people(
    jobber: JobberClient, people: Sequence[Person], settings: Settings, today: date
) -> Counter[str]:
    """Returns how many of each thing this run added."""
    seeder = Seeder(jobber, settings, today)
    for number, person in enumerate(people, 1):
        try:
            await seeder.person(person)
        except JobberError as error:
            raise JobberError(f"{person.key} ({number} of {len(people)}): {error}") from error
        if number % 10 == 0:
            print(f"{number} of {len(people)} done", flush=True)
    return seeder.added


async def main() -> None:
    config = load_config(os.environ)
    inbox = required(os.environ, "TEST_EMAIL")
    settings = load_settings(SETTINGS_PATH)
    async with httpx.AsyncClient(timeout=JOBBER_TIMEOUT) as http:
        jobber = JobberClient(
            http, Store(config.db_path), config.jobber, config.jobber_api_version
        )
        # Before any write: the wrong account would not have these users.
        users = {user["id"] for user in (await jobber.gql(USERS))["users"]["nodes"]}
        if not set(settings.staff.techs + settings.staff.advisor) <= users:
            raise ValueError("this Jobber account does not have the staff in settings.yaml")
        people = plan(inbox, settings)
        added = await seed_people(jobber, people, settings, settings.local_now().date())
    print(f"{len(people)} people checked. Added: {dict(added) or 'nothing'}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (ValueError, JobberError) as error:
        sys.exit(f"seeding failed: {error}")
