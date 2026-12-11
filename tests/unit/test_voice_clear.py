import asyncio
import logging
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from booking_core.jobber import App, JobberClient, JobberUnavailable
from booking_core.store import Booking, Store, Tokens
from reactivation.release import hourly
from voice_line.clear import clear_old_calls

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
BOOKING = Booking(
    idempotency_key="k-old",
    lead_id="call-1",
    jobber_client_id="client-old",
    kind="job",
    jobber_parent_id="job-old",
    jobber_item_id="visit-old",
    visit_type="repair",
    staff_id="tech-a",
    start_at="2026-12-11T15:00:00+00:00",
    end_at="2026-12-11T16:30:00+00:00",
)
NEW = replace(
    BOOKING,
    idempotency_key="k-new",
    lead_id="call-2",
    jobber_client_id="client-new",
    jobber_parent_id="job-new",
    jobber_item_id="visit-new",
)
CLOSED = {"jobClose": {"userErrors": []}}
ARCHIVED = {"clientArchive": {"userErrors": []}}


@pytest.fixture
def store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "app.db")
    for booking, made in ((BOOKING, "2026-12-09 11:00:00"), (NEW, "2026-12-10 11:00:00")):
        store.save_booking(booking)
        with store.db:
            store.db.execute(
                "UPDATE bookings SET created_at = ? WHERE idempotency_key = ?",
                (made, booking.idempotency_key),
            )
    return store


def test_old_calls_are_closed_in_jobber_then_forgotten(wire, store: Store) -> None:
    jobber = wire(CLOSED, ARCHIVED)

    summary = asyncio.run(clear_old_calls(jobber.client, store, NOW))

    assert summary == "cleared 1 bookings, 0 moved leftovers"
    assert [sent["variables"]["id"] for sent in jobber.sent] == ["job-old", "client-old"]
    assert store.booking_by_key("k-old") is None
    assert store.booking_by_key("k-new") == NEW


def queue_stale(store: Store) -> None:
    with store.db:
        store.db.execute("INSERT INTO stale_items VALUES ('job-stale', 'job')")
        store.db.execute("INSERT INTO stale_items VALUES ('req-stale', 'assessment')")


def test_the_clear_run_closes_leftovers_from_moves(wire, store: Store) -> None:
    queue_stale(store)
    jobber = wire(CLOSED, {"requestArchive": {"userErrors": []}}, CLOSED, ARCHIVED)

    summary = asyncio.run(clear_old_calls(jobber.client, store, NOW))

    assert summary == "cleared 1 bookings, 2 moved leftovers"
    assert [sent["variables"]["id"] for sent in jobber.sent][:2] == ["job-stale", "req-stale"]
    assert store.stale_items() == []


def test_a_refused_leftover_is_forgotten_not_retried_forever(wire, store: Store) -> None:
    queue_stale(store)
    refusal = {"jobClose": {"userErrors": [{"message": "closed", "path": ["jobId"]}]}}
    jobber = wire(refusal, {"requestArchive": {"userErrors": []}}, CLOSED, ARCHIVED)

    asyncio.run(clear_old_calls(jobber.client, store, NOW))

    assert store.stale_items() == []


def test_jobber_down_keeps_the_leftovers_for_the_next_run(tmp_path: Path, store: Store) -> None:
    queue_stale(store)
    keeper = Store(tmp_path / "tokens.db")
    keeper.save_tokens(Tokens("access", "refresh", 4_000_000_000))

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    jobber = JobberClient(
        httpx.AsyncClient(transport=httpx.MockTransport(down)),
        keeper,
        App("client-id", "client-secret"),
        "2026-09-25",
    )

    with pytest.raises(JobberUnavailable):
        asyncio.run(clear_old_calls(jobber, store, NOW))

    assert len(store.stale_items()) == 2


def test_jobber_down_keeps_the_rows_for_the_next_run(tmp_path: Path, store: Store) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    keeper = Store(tmp_path / "tokens.db")
    keeper.save_tokens(Tokens("access", "refresh", 4_000_000_000))
    jobber = JobberClient(
        httpx.AsyncClient(transport=httpx.MockTransport(down)),
        keeper,
        App("client-id", "client-secret"),
        "2026-09-25",
    )

    with pytest.raises(JobberUnavailable):
        asyncio.run(clear_old_calls(jobber, store, NOW))

    assert store.booking_by_key("k-old") == BOOKING


def test_hourly_logs_its_name(caplog: pytest.LogCaptureFixture) -> None:
    async def run() -> str:
        return "cleared 0 bookings"

    async def stop(seconds: float) -> None:
        raise asyncio.CancelledError

    with caplog.at_level(logging.INFO), pytest.raises(asyncio.CancelledError):
        asyncio.run(hourly(run, stop, name="clear calls"))

    assert "clear calls run" in caplog.text
