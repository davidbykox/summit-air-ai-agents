"""`make lists` against a fake GHL: who is queued, and that a second run adds nobody."""

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from test_booking import SETTINGS
from test_lists import NOW, ago, customer, quote

from booking_core.store import Store
from reactivation.ghl import FIELDS, board
from reactivation.lists import PAST, STALE, Customer, Report, build_lists
from scripts.ghl import Ghl, GhlError

STAGES = (
    *("Queued", "Contacted", "Talking", "Booked", "Later"),
    *("Won", "Lost", "Emergency", "Needs human", "No reply"),
)


class FakeGhl:
    def __init__(self) -> None:
        self.contacts: dict[str, dict] = {}  # by email
        self.opportunities: list[dict] = []
        self.writes: list[str] = []
        self.stages = STAGES
        self.fields = FIELDS
        self.throttle = 0  # how many calls to refuse first

    def client(self) -> Ghl:
        async def no_wait(seconds: float) -> None:
            pass

        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        return Ghl(http, "token", "loc", sleep=no_wait)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.throttle:
            self.throttle -= 1
            return httpx.Response(429, json={})
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if method != "GET":
            self.writes.append(f"{method} {path}")
        if path == "/opportunities/pipelines":
            stages = [{"id": f"stage-{name}", "name": name} for name in self.stages]
            return self.reply(pipelines=[{"id": "pipe", "name": "Reactivation", "stages": stages}])
        if path == "/locations/loc/customFields":
            found = [{"id": f"field-{key}", "fieldKey": f"contact.{key}"} for key in self.fields]
            return self.reply(customFields=found)
        if path == "/contacts/search/duplicate":
            return self.reply(contact=self.contacts.get(request.url.params["email"]))
        if path == "/contacts/upsert":
            contact = self.contacts.setdefault(
                body["email"], {"id": f"contact-{len(self.contacts) + 1}", "tags": []}
            )
            contact |= {key: value for key, value in body.items() if key != "locationId"}
            return self.reply(contact=contact)
        if path.endswith("/tags"):
            contact = self.by_id(path.split("/")[2])
            tags = set(contact["tags"])
            tags = tags - set(body["tags"]) if method == "DELETE" else tags | set(body["tags"])
            contact["tags"] = sorted(tags)
            return self.reply(tags=contact["tags"])
        if path.startswith("/contacts/") and method == "GET":
            return self.reply(contact=self.by_id(path.split("/")[2]))
        if path == "/opportunities/search":
            wanted = request.url.params["contact_id"]
            return self.reply(
                opportunities=[o for o in self.opportunities if o["contactId"] == wanted]
            )
        if path == "/opportunities/" and method == "POST":
            made = body | {"id": f"opp-{len(self.opportunities) + 1}"}
            self.opportunities.append(made)
            return self.reply(opportunity=made)
        if path.startswith("/opportunities/") and method == "PUT":
            found = next(o for o in self.opportunities if path.endswith(o["id"]))
            found |= body
            return self.reply(opportunity=found)
        return httpx.Response(404, json={})

    def by_id(self, contact_id: str) -> dict:
        return next(c for c in self.contacts.values() if c["id"] == contact_id)

    @staticmethod
    def reply(**body: object) -> httpx.Response:
        return httpx.Response(200, json=body)


def person(number: int, **changes: object) -> Customer:
    plain = customer(client_id=f"client-{number}", email=f"me+{number}@example.com")
    return replace(plain, **changes)


def run(
    fake: FakeGhl, store: Store, people: list[Customer], now: datetime = NOW
) -> Report:
    async def build() -> Report:
        ghl = fake.client()
        return await build_lists(people, await board(ghl), ghl, store, SETTINGS, now)

    return asyncio.run(build())


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "lists.db")


def test_each_contact_is_queued_with_its_value_and_fields(store: Store) -> None:
    fake = FakeGhl()
    stale = person(1, quotes=(quote(60, 8200),))
    past = person(2, completed=(ago(400),))

    report = run(fake, store, [past, stale])

    assert report.queued == {STALE: 1, PAST: 1}
    first, second = fake.opportunities
    assert (first["pipelineStageId"], first["status"], first["monetaryValue"]) == (
        "stage-Queued",
        "open",
        8200,
    )
    assert second["monetaryValue"] == SETTINGS.reactivation.tune_up_price
    contact = fake.contacts["me+1@example.com"]
    assert contact["tags"] == ["react"]
    assert "phone" not in contact  # email only, and no merge by a shared phone
    values = {field["id"]: field["field_value"] for field in contact["customFields"]}
    assert values == {
        "field-jobber_client_id": "client-1",
        "field-jobber_quote_id": stale.quotes[0].id,
        "field-quote_total": 8200,
        "field-quote_title": "heating and cooling work",
    }
    values = {
        field["id"]: field["field_value"]
        for field in fake.contacts["me+2@example.com"]["customFields"]
    }
    assert values["field-last_service_date"] == ago(400).isoformat()
    assert [row.quote_id for row in store.campaign("client-1")] == [stale.quotes[0].id]
    assert [row.list for row in store.campaign("client-2")] == [PAST]


def test_a_second_run_adds_nothing(store: Store) -> None:
    fake = FakeGhl()
    people = [person(1, quotes=(quote(60),)), person(2, completed=(ago(400),))]
    run(fake, store, people)
    writes = len(fake.writes)

    report = run(fake, store, people)

    assert len(fake.writes) == writes
    assert len(fake.opportunities) == 2
    assert report.queued == {}
    assert report.skipped == {"in a campaign in the last 90 days": 2}
    assert len(store.campaign("client-2")) == 1


def test_skips_are_counted_logged_and_never_written(store: Store) -> None:
    fake = FakeGhl()
    fake.contacts["me+1@example.com"] = {
        "id": "old",
        "tags": [],
        "dndSettings": {"Email": {"status": "active"}},
    }
    people = [
        person(1, completed=(ago(400),)),
        person(2, completed=(ago(400),), email=None),
        person(3),  # on neither list: not a skip
    ]

    report = run(fake, store, people)

    assert report.skipped == {"do not contact": 1, "no email": 1}
    assert fake.writes == []
    assert sorted(store.skips()) == [("client-1", "do not contact"), ("client-2", "no email")]


def test_one_email_is_listed_once_for_its_most_valuable_client(store: Store) -> None:
    fake = FakeGhl()
    small = person(1, completed=(ago(400),))
    big = person(2, quotes=(quote(60),), email=small.email)

    report = run(fake, store, [small, big])

    assert report.queued == {STALE: 1}
    assert report.skipped == {"email shared with another listed client": 1}


@pytest.mark.parametrize(
    ("duplicate", "reason"),
    [
        ({"tags": frozenset({"do-not-contact"})}, "do not contact"),
        ({"open_work": True}, "open job or upcoming visit"),
        ({"quotes": (quote(10),)}, "quote under 30 days old"),
    ],
)
def test_a_second_record_with_the_same_email_can_rule_it_out(
    store: Store, duplicate: dict, reason: str
) -> None:
    fake = FakeGhl()
    listed = person(1, quotes=(quote(60),))
    other = person(2, email=listed.email, **duplicate)  # on neither list

    report = run(fake, store, [listed, other])

    assert report.skipped == {reason: 1}
    assert fake.writes == []


def test_a_run_that_broke_off_before_saving_is_finished_without_a_duplicate(
    store: Store,
) -> None:
    fake = FakeGhl()
    people = [person(1, quotes=(quote(60),))]
    run(fake, store, people)
    store.db.execute("DELETE FROM campaign_contacts")  # GHL has it, the database does not

    report = run(fake, store, people)

    assert report.queued == {STALE: 1}
    assert len(fake.opportunities) == 1


def test_an_opportunity_that_moved_on_is_left_where_it_is(store: Store) -> None:
    fake = FakeGhl()
    people = [person(1, quotes=(quote(60),))]
    run(fake, store, people)
    store.db.execute("DELETE FROM campaign_contacts")
    fake.opportunities[0]["pipelineStageId"] = "stage-Booked"
    writes = len(fake.writes)

    report = run(fake, store, people)

    assert fake.opportunities[0]["pipelineStageId"] == "stage-Booked"
    assert len(fake.writes) == writes  # not even the contact
    assert report.skipped == {"already further along in the pipeline": 1}
    assert store.campaign("client-1") == []


def test_another_client_with_the_same_email_does_not_take_over_the_contact(
    store: Store,
) -> None:
    fake = FakeGhl()
    first = person(1, quotes=(quote(60),))
    run(fake, store, [first])
    writes = len(fake.writes)

    report = run(fake, store, [person(2, email=first.email, completed=(ago(400),))])

    assert len(fake.writes) == writes
    assert report.skipped == {"in a campaign in the last 90 days": 1}


@pytest.mark.parametrize("stage", ["Contacted", "No reply", "Later", "Lost"])
def test_after_the_cooldown_a_quiet_opportunity_goes_back_to_queued(
    store: Store, stage: str
) -> None:
    fake = FakeGhl()
    run(fake, store, [person(1, quotes=(quote(60),))])
    fake.opportunities[0] |= {"pipelineStageId": f"stage-{stage}", "status": "lost"}

    # The quote is gone by now: the client is back as a past customer.
    people = [person(1, completed=(ago(400),))]
    report = run(fake, store, people, NOW + timedelta(days=90))

    assert report.queued == {PAST: 1}
    (only,) = fake.opportunities
    assert (only["pipelineStageId"], only["status"]) == ("stage-Queued", "open")
    values = {
        field["id"]: field["field_value"]
        for field in fake.contacts["me+1@example.com"]["customFields"]
    }
    assert (values["field-jobber_quote_id"], values["field-quote_total"]) == ("", "")
    assert values["field-quote_title"] == ""


@pytest.mark.parametrize("stage", ["Talking", "Booked", "Won", "Emergency", "Needs human"])
def test_after_the_cooldown_a_live_or_won_opportunity_stays(store: Store, stage: str) -> None:
    fake = FakeGhl()
    people = [person(1, completed=(ago(400),))]
    run(fake, store, people)
    fake.opportunities[0]["pipelineStageId"] = f"stage-{stage}"
    writes = len(fake.writes)

    report = run(fake, store, people, NOW + timedelta(days=90))

    assert report.skipped == {"already further along in the pipeline": 1}
    assert len(fake.writes) == writes


def test_a_throttled_call_is_tried_again(store: Store) -> None:
    fake = FakeGhl()
    fake.throttle = 2

    report = run(fake, store, [person(1, completed=(ago(400),))])

    assert report.queued == {PAST: 1}


@pytest.mark.parametrize(
    ("part", "value", "named"),
    [("stages", ("Contacted",), "Queued"), ("fields", FIELDS[1:], FIELDS[0])],
)
def test_a_missing_stage_or_field_stops_before_any_write(
    store: Store, part: str, value: tuple, named: str
) -> None:
    fake = FakeGhl()
    setattr(fake, part, value)

    with pytest.raises(GhlError, match=named):
        run(fake, store, [person(1, completed=(ago(400),))])

    assert fake.writes == []
