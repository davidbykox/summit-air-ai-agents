"""The daily batch: who is started, how many, and when."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from test_booking import SETTINGS
from test_build_lists import FakeGhl, person, run
from test_lists import NOW, ago, quote

from booking_core.store import Store
from reactivation.ghl import board
from reactivation.lists import Customer
from reactivation.release import Released, hourly, release_batch

CAP = SETTINGS.reactivation.daily_cap


def stale(number: int, total: float = 6000) -> Customer:
    quoted = replace(quote(60, total), id=f"quote-{number}", title="3-ton AC replacement")
    return person(number, quotes=(quoted,))


class Batch:
    def __init__(self, tmp_path: Path, people: list[Customer]) -> None:
        self.store = Store(tmp_path / "batch.db")
        self.ghl = FakeGhl()
        self.people = people
        self.reads = 0
        self.refuse_start = False
        run(self.ghl, self.store, people)

    def release(
        self, now: datetime = NOW, bought: frozenset[str] = frozenset()
    ) -> Released:
        async def read() -> list[Customer]:
            self.reads += 1
            return self.people

        def handle(request: httpx.Request) -> httpx.Response:
            if self.refuse_start and b"react-start" in request.content:
                return httpx.Response(500, json={})
            return self.ghl.handle(request)

        async def go() -> Released:
            ghl = self.ghl.client()
            ghl.http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            target = await board(ghl)
            return await release_batch(read, target, ghl, self.store, SETTINGS, now, bought)

        return asyncio.run(go())

    def started(self) -> list[int]:
        return sorted(
            int(email.split("+")[1].split("@")[0])
            for email, contact in self.ghl.contacts.items()
            if "react-start" in contact["tags"]
        )


def test_two_runs_on_one_day_start_one_days_cap_in_total(tmp_path: Path) -> None:
    people = CAP + 5
    batch = Batch(tmp_path, [stale(n, 4000 + n) for n in range(1, people + 1)])

    first = batch.release()
    second = batch.release(NOW + timedelta(hours=1))

    assert (first.started, second.started) == (CAP, 0)
    assert batch.started() == list(range(6, people + 1))  # the highest values
    assert batch.reads == 1  # a full day asks Jobber nothing

    assert batch.release(NOW + timedelta(days=1)).started == 5


@pytest.mark.parametrize(("hour", "sends"), [(7, 0), (8, 0), (9, 1), (19, 1), (20, 0)])
def test_contacts_start_only_between_9am_and_quiet_hours(
    tmp_path: Path, hour: int, sends: int
) -> None:
    batch = Batch(tmp_path, [stale(1)])

    assert batch.release(NOW.replace(hour=hour)).started == sends
    assert batch.reads == sends


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"tags": frozenset({"do-not-contact"})}, "do not contact"),
        ({"open_work": True}, "open job or upcoming visit"),
        ({"quotes": (replace(quote(60), id="quote-1", status="approved"),)}, "no longer due"),
        ({"quotes": (quote(60), quote(5))}, "no longer due"),  # the queued quote is gone
        ({"email": "me+99@example.com"}, "email changed"),
    ],
)
def test_a_contact_ruled_out_after_queueing_stays_queued(
    tmp_path: Path, change: dict, reason: str
) -> None:
    batch = Batch(tmp_path, [stale(1, 9000), stale(2, 5000)])
    batch.people[0] = replace(batch.people[0], **change)

    report = batch.release()

    assert (report.started, report.held) == (1, {reason: 1})
    assert batch.started() == [2]
    assert batch.store.campaign("client-1")[0].released_at is None
    assert ("client-1", reason) in batch.store.skips()


@pytest.mark.parametrize(
    ("contact", "stage", "reason"),
    [
        ({"dnd": True}, "Queued", "do not contact"),
        ({"tags": ["react", "ai-paused"]}, "Queued", "tagged ai-paused"),
        ({"tags": ["react", "quote-won"]}, "Queued", "tagged quote-won"),
        ({}, "Talking", "no longer Queued"),
    ],
)
def test_what_ghl_says_can_hold_a_contact_back(
    tmp_path: Path, contact: dict, stage: str, reason: str
) -> None:
    batch = Batch(tmp_path, [stale(1)])
    batch.ghl.contacts["me+1@example.com"] |= contact
    batch.ghl.opportunities[0]["pipelineStageId"] = f"stage-{stage}"

    assert batch.release().held == {reason: 1}
    assert batch.started() == []


def test_the_emails_get_the_quotes_job_and_total_before_they_start(tmp_path: Path) -> None:
    batch = Batch(tmp_path, [stale(1, 9000)])
    batch.ghl.writes.clear()

    batch.release()

    sent = batch.ghl.contacts["me+1@example.com"]["customFields"]
    values = {field["id"]: field["field_value"] for field in sent}
    assert values["field-quote_title"] == "3-ton AC replacement"
    assert values["field-quote_total"] == 9000
    assert batch.ghl.writes == ["POST /contacts/upsert", "POST /contacts/contact-1/tags"]


@pytest.mark.parametrize(
    "title",
    [
        "AC replacement ($900 off)",
        "Furnace swap 4,500 installed",
        "Heat pump - 9k",
        "AC replacement 15% off this week",
        "USD 900 furnace",
        "Free thermostat with new AC",
        "",
    ],
)
def test_a_title_that_could_state_a_price_or_offer_is_not_sent(
    tmp_path: Path, title: str
) -> None:
    quoted = replace(quote(60), id="quote-1", title=title)
    batch = Batch(tmp_path, [person(1, quotes=(quoted,))])

    batch.release()

    sent = batch.ghl.contacts["me+1@example.com"]["customFields"]
    values = {field["id"]: field["field_value"] for field in sent}
    assert values["field-quote_title"] == "heating and cooling work"


def test_someone_who_bought_but_could_not_be_marked_is_not_started(tmp_path: Path) -> None:
    batch = Batch(tmp_path, [stale(1, 9000), stale(2, 5000)])

    report = batch.release(bought=frozenset({"contact-1"}))

    assert report.held == {"approved a quote": 1}
    assert batch.started() == [2]


def test_a_second_round_removes_the_old_start_tag_so_the_workflow_fires(tmp_path: Path) -> None:
    batch = Batch(tmp_path, [person(1, completed=(ago(400),))])
    batch.ghl.contacts["me+1@example.com"]["tags"] = ["react", "react-start"]
    batch.ghl.writes.clear()

    batch.release()

    assert batch.ghl.writes[1:] == [
        "DELETE /contacts/contact-1/tags",
        "POST /contacts/contact-1/tags",
    ]


def test_a_start_ghl_refuses_still_counts_toward_the_cap_and_is_reported(
    tmp_path: Path,
) -> None:
    batch = Batch(tmp_path, [stale(1)])
    batch.refuse_start = True

    report = batch.release()

    assert report.started == 0 and "contact-1" in report.problems[0]
    assert batch.store.campaign("client-1")[0].released_at == NOW.isoformat()


def test_a_failed_hourly_run_does_not_end_the_schedule() -> None:
    runs, waits = [], []

    async def fail() -> str:
        runs.append(1)
        raise KeyError("me@example.com")

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(hourly(fail, sleep))

    assert (len(runs), waits) == (2, [3600, 3600])
