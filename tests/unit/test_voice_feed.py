from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from booking_core.settings import load_settings
from booking_core.store import Booking, Store, Tokens
from server import SETTINGS_PATH, create_app, load_config
from tests.unit.test_server import ENV, HOST, empty_calendar
from voice_line.feed import build_feed

NOW = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
BOOKING = Booking(
    idempotency_key="secret-key-1",
    lead_id="call-1",
    jobber_client_id="client-1",
    kind="job",
    jobber_parent_id="job-1",
    jobber_item_id="visit-1",
    visit_type="emergency",
    staff_id="tech-a",
    start_at="2026-12-11T16:00:00+00:00",
    end_at="2026-12-11T18:00:00+00:00",
)
SETTINGS = load_settings(SETTINGS_PATH)


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "app.db")


def test_a_visit_shows_only_its_label_and_times(store: Store) -> None:
    store.save_booking(BOOKING)
    visit = build_feed(store, SETTINGS, NOW)["visits"][0]
    assert set(visit) == {"id", "label", "start", "end"}
    assert visit["label"] == "Emergency repair"
    assert (visit["start"], visit["end"]) == (BOOKING.start_at, BOOKING.end_at)
    assert "secret-key-1" not in visit["id"] and len(visit["id"]) == 12


def test_the_feed_names_the_zone_and_the_open_hours(store: Store) -> None:
    feed = build_feed(store, SETTINGS, NOW)
    assert feed["timezone"] == SETTINGS.timezone
    assert feed["hours"]["mon"] == ["08:00", "18:00"] and "sun" not in feed["hours"]


def test_estimates_are_labelled_and_finished_visits_are_left_out(store: Store) -> None:
    store.save_booking(BOOKING)
    store.save_booking(replace(BOOKING, idempotency_key="k2", visit_type="estimate", kind="assessment",
                               start_at="2026-12-12T16:00:00+00:00", end_at="2026-12-12T17:00:00+00:00"))
    store.save_booking(replace(BOOKING, idempotency_key="k3", end_at="2026-12-11T14:00:00+00:00",
                               start_at="2026-12-11T12:00:00+00:00"))
    labels = [v["label"] for v in build_feed(store, SETTINGS, NOW)["visits"]]
    assert labels == ["Emergency repair", "Estimate"]


def feed_client(tmp_path: Path, voice: bool) -> TestClient:
    env = ENV | {"DB_PATH": str(tmp_path / "app.db")} | ({"VOICE_LINE": "1"} if voice else {})
    config = load_config(env)
    Store(config.db_path).save_tokens(Tokens("access", "refresh", 4_000_000_000))
    http = httpx.AsyncClient(transport=httpx.MockTransport(empty_calendar))
    return TestClient(create_app(config, http), base_url=f"https://{HOST}")


def test_the_feed_is_public_but_only_to_the_pages_origin(tmp_path: Path) -> None:
    with feed_client(tmp_path, voice=True) as client:
        reply = client.get("/calendar.json")  # no token
    assert reply.status_code == 200 and reply.json()["visits"] == []
    assert reply.headers["access-control-allow-origin"] == "https://davidbykox.github.io"
    assert reply.headers["cache-control"] == "no-store"


def test_there_is_no_feed_unless_the_voice_line_is_on(tmp_path: Path) -> None:
    with feed_client(tmp_path, voice=False) as client:
        assert client.get("/calendar.json").status_code == 401
