import asyncio
import json
import re
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from test_booking import SETTINGS

from booking_core.clients import to_e164
from booking_core.jobber import App, JobberClient
from booking_core.store import Store, Tokens
from scripts.run_scenarios import AREA_CODES
from scripts.seed_reactivation import Person, plan, seed_people

INBOX = "me@example.com"
TODAY = date(2026, 11, 29)


@pytest.fixture(scope="module")
def people() -> list[Person]:
    return plan(INBOX, SETTINGS)


def clean(person: Person) -> bool:
    """Nothing about them should make the list builder skip them."""
    recent = person.quote is not None and person.quote.days_ago < 30
    return bool(person.email) and not (person.do_not_contact or person.upcoming or recent)


def test_twenty_stale_quotes_worth_about_180k_are_ready_to_list(people: list[Person]) -> None:
    quoted = [p for p in people if clean(p) and p.quote]

    oldest, newest = SETTINGS.reactivation.stale_quote_days[::-1]
    assert len(quoted) == 20
    assert 175_000 <= sum(p.quote.total for p in quoted) <= 185_000
    assert all(4_000 <= p.quote.total <= 15_000 for p in quoted)
    # Room to spare: they must still be stale some weeks after seeding.
    assert all(newest <= p.quote.days_ago <= oldest - 21 for p in quoted)


def test_sixty_past_customers_are_ready_to_list(people: list[Person]) -> None:
    past = [p for p in people if clean(p) and not p.quote]

    assert len(past) == 60
    assert all(320 <= p.completed_days_ago <= 700 for p in past)


def test_every_skip_rule_has_someone_to_skip(people: list[Person]) -> None:
    assert sum(p.do_not_contact for p in people) >= 3
    assert any(p.upcoming and p.quote for p in people)
    assert any(p.upcoming and not p.quote for p in people)
    assert any(p.quote and p.quote.days_ago < 30 for p in people)
    assert any(p.email is None for p in people)
    # On both lists: the quote wins.
    assert any(clean(p) and p.quote and p.completed_days_ago for p in people)


def test_every_message_goes_to_the_testers_own_inbox(people: list[Person]) -> None:
    emails = [p.email for p in people if p.email]

    assert all(re.fullmatch(r"me\+[\w-]+@example\.com", email) for email in emails)
    assert len(set(emails)) == len(emails)


def test_phones_are_fictional_and_clear_of_demo_1(people: list[Person]) -> None:
    numbers = [to_e164(p.phone) for p in people]

    assert len(set(numbers)) == len(people)
    taken = {str(code) for code in (212, 646, *AREA_CODES)}
    for number in numbers:
        assert re.fullmatch(r"\+1\d{3}55501\d\d", number)
        assert number[2:5] not in taken
    assert all(p.zip_code in SETTINGS.service_zips for p in people)


class FakeJobber:
    """Just enough of Jobber to see what the seed creates."""

    def __init__(self) -> None:
        self.clients: dict[str, dict] = {}
        self.made: list[str] = []  # mutation names, in order

    def client(self, **fields: object) -> JobberClient:
        store: Store = fields["store"]
        store.save_tokens(Tokens("access", "refresh", 4_000_000_000))
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        return JobberClient(http, store, App("id", "secret"), "2026-09-25")

    def handle(self, request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        kind, name = re.search(r"(query|mutation) (\w+)", sent["query"]).groups()
        if kind == "mutation":
            self.made.append(name)
        data = getattr(self, name)(sent["variables"])
        return httpx.Response(200, json={"data": data})

    def Search(self, variables: dict) -> dict:
        found = [
            node
            for node in self.clients.values()
            if any(variables["term"] in e["address"] for e in node["emails"])
            or any(variables["term"] in p["number"] for p in node["phones"])
        ]
        return {"clients": {"nodes": found, "pageInfo": {"hasNextPage": False}}}

    def Create(self, variables: dict) -> dict:
        details = variables["input"]
        number = len(self.clients) + 1
        address = details["properties"][0]["address"]
        home = {
            "id": f"home-{number}",
            "address": {"street": address["street1"], "postalCode": address["postalCode"]},
        }
        node = {
            "id": f"client-{number}",
            "isArchived": False,
            "phones": [{"number": p["number"]} for p in details["phones"]],
            "emails": [{"address": e["address"]} for e in details["emails"]],
            "clientProperties": {"nodes": [home], "pageInfo": {"hasNextPage": False}},
            "tags": [],
            "quotes": [],
            "jobs": [],
            "input": details,
        }
        self.clients[node["id"]] = node
        return {"clientCreate": {"client": node, "userErrors": []}}

    def Seeded(self, variables: dict) -> dict:
        node = self.clients[variables["id"]]
        return {
            "client": {
                "tags": {"nodes": [{"label": label} for label in node["tags"]]},
                "quotes": {"nodes": node["quotes"]},
                "jobs": {
                    "nodes": [
                        job | {"visits": {"nodes": job["visits"]}} for job in node["jobs"]
                    ]
                },
            }
        }

    def Tag(self, variables: dict) -> dict:
        self.clients[variables["id"]]["tags"] += variables["tags"]
        return {"clientEdit": {"userErrors": []}}

    def Quote(self, variables: dict) -> dict:
        attributes = variables["attributes"]
        quotes = self.clients[attributes["clientId"]]["quotes"]
        quote = {
            "id": f"quote-{attributes['clientId']}",
            "title": attributes["title"],
            "quoteStatus": "awaiting_response",
            "sentAt": f"{TODAY}T12:00:00Z",
            "total": sum(line["unitPrice"] for line in attributes["lineItems"]),
        }
        quotes.append(quote)
        return {"quoteCreate": {"quote": {"id": quote["id"]}, "userErrors": []}}

    def Backdate(self, variables: dict) -> dict:
        for node in self.clients.values():
            for quote in node["quotes"]:
                if quote["id"] == variables["id"]:
                    quote["sentAt"] = variables["sentAt"]
        return {"quoteEdit": {"userErrors": []}}

    def Job(self, variables: dict) -> dict:
        details = variables["input"]
        owner = self.clients[details["propertyId"].replace("home", "client")]
        job_id = f"job-{owner['id']}-{len(owner['jobs'])}"
        job = {
            "id": job_id,
            "title": details["title"],
            "completedAt": None,
            "visits": [{"id": f"visit-{job_id}", "isComplete": False}],
        }
        owner["jobs"].append(job)
        return {"jobCreate": {"job": job | {"visits": {"nodes": job["visits"]}}, "userErrors": []}}

    def Complete(self, variables: dict) -> dict:
        for node in self.clients.values():
            for job in node["jobs"]:
                for visit in job["visits"]:
                    if visit["id"] == variables["id"]:
                        visit["isComplete"] = True
        return {"visitComplete": {"userErrors": []}}

    def Close(self, variables: dict) -> dict:
        for node in self.clients.values():
            for job in node["jobs"]:
                if job["id"] == variables["id"]:
                    job["completedAt"] = f"{variables['completedOn']}T23:59:59Z"
        return {"jobClose": {"userErrors": []}}


def run(fake: FakeJobber, tmp_path: Path, people: list[Person]):
    jobber = fake.client(store=Store(tmp_path / "seed.db"))
    return asyncio.run(seed_people(jobber, people, SETTINGS, TODAY))


def pick(people: list[Person], key: str) -> Person:
    return next(p for p in people if p.key == key)


def test_a_stale_quote_is_made_then_backdated_with_no_jobber_follow_ups(
    tmp_path: Path, people: list[Person]
) -> None:
    fake, person = FakeJobber(), pick(people, "q02")

    run(fake, tmp_path, [person])

    (node,) = fake.clients.values()
    assert fake.made == ["Create", "Quote", "Backdate"]
    assert node["input"]["receivesQuoteFollowUps"] is False
    assert node["quotes"][0]["total"] == person.quote.total
    sent = node["quotes"][0]["sentAt"][:10]
    assert sent == (TODAY - timedelta(days=person.quote.days_ago)).isoformat()


def test_a_past_job_ends_completed_and_a_do_not_contact_client_is_tagged(
    tmp_path: Path, people: list[Person]
) -> None:
    fake, person = FakeJobber(), pick(people, "x03")

    run(fake, tmp_path, [person])

    (node,) = fake.clients.values()
    assert node["tags"] == ["do-not-contact"]
    done = (TODAY - timedelta(days=person.completed_days_ago)).isoformat()
    assert node["jobs"][0]["completedAt"].startswith(done)


def test_seeding_twice_adds_nothing(tmp_path: Path, people: list[Person]) -> None:
    fake = FakeJobber()
    first = run(fake, tmp_path, people)
    made = len(fake.made)

    second = run(fake, tmp_path, people)

    assert len(fake.clients) == len(people)
    assert len(fake.made) == made
    assert (first["clients"], second["clients"]) == (len(people), 0)


def test_an_interrupted_run_is_finished_by_the_next(
    tmp_path: Path, people: list[Person]
) -> None:
    fake, person = FakeJobber(), pick(people, "p01")
    run(fake, tmp_path, [person])
    (node,) = fake.clients.values()
    node["jobs"][0]["completedAt"] = None  # the close never happened
    fake.made.clear()

    run(fake, tmp_path, [person])

    assert fake.made == ["Close"]


def test_an_approved_quote_is_left_alone(tmp_path: Path, people: list[Person]) -> None:
    fake, person = FakeJobber(), pick(people, "q02")
    run(fake, tmp_path, [person])
    (node,) = fake.clients.values()
    node["quotes"][0] |= {"quoteStatus": "approved", "sentAt": None}
    fake.made.clear()

    run(fake, tmp_path, [person])

    assert fake.made == []
