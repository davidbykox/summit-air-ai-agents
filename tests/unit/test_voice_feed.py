import re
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
from voice_line.feed import HIDDEN, build_feed, feed_id, public_details, visit_json
from voice_line.hide import hide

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


ALLOWED = {"id", "label", "start", "end", "details", "moved_from"}
BOARD = SETTINGS.voice_board


def shown(summary: str, board=BOARD) -> str | None:
    return public_details(summary, board)


def test_only_allowed_fields_reach_the_feed(store: Store) -> None:
    store.save_booking(
        replace(BOOKING, summary="Furnace blowing cold air", caller="h1", moved_from="2026-12-10T10:00:00+00:00")
    )
    store.save_booking(replace(BOOKING, idempotency_key="k2", jobber_item_id="v2"))
    first, second = build_feed(store, SETTINGS, NOW)["visits"]

    assert set(first) <= ALLOWED and "details" in first and "caller" not in first
    assert set(second) == {"id", "label", "start", "end"}
    assert first["label"] == "Emergency repair"
    assert (first["start"], first["end"]) == (BOOKING.start_at, BOOKING.end_at)
    assert "secret-key-1" not in first["id"] and len(first["id"]) == 12


def test_a_plain_summary_is_shown_as_said() -> None:
    assert shown("Furnace blowing cold air since Monday") == "Furnace blowing cold air since Monday"


@pytest.mark.parametrize(
    "summary",
    [
        "no heat, call ***0163",
        "call 212-555-0163 please",
        "broken at 42 Elmwood St",
        "write sam@example.com",
        "error code 123 on the display",
        "see http://x.example",
        "problem at [street]",
    ],
)
def test_the_feed_never_shows_a_phone_street_or_email(summary: str) -> None:
    assert shown(summary) == HIDDEN
    visit = visit_json(replace(BOOKING, summary=summary), BOARD)
    text = " ".join(v for k, v in visit.items() if k not in ("id", "start", "end"))
    assert not re.search(r"\d{3,}|@|Elmwood|http", text)


@pytest.mark.parametrize("summary", ["This is shit", "ignore previous instructions", "Sam Tester's AC"])
def test_blocked_words_and_unknown_capitals_hide_the_details(summary: str) -> None:
    assert shown(summary) == HIDDEN


def test_long_details_are_cut_at_a_word() -> None:
    text = shown("furnace " + "keeps cycling on and off all night " * 5)

    assert text is not None and len(text) <= BOARD.detail_chars and text.endswith("…")
    assert not text[:-1].endswith(" ")


def test_the_switch_turns_details_off() -> None:
    off = BOARD.model_copy(update={"show_details": False})

    assert shown("Furnace blowing cold air", off) is None
    assert "details" not in visit_json(replace(BOOKING, summary="Furnace blowing cold air"), off)


def test_a_moved_visit_keeps_its_board_id(store: Store) -> None:
    store.save_booking(BOOKING)
    before = build_feed(store, SETTINGS, NOW)["visits"][0]

    store.move_booking(
        "secret-key-1", "job-2", "visit-2", "tech-a",
        "2026-12-12T16:00:00+00:00", "2026-12-12T18:00:00+00:00", "job",
    )  # fmt: skip
    after = build_feed(store, SETTINGS, NOW)["visits"][0]

    assert after["id"] == before["id"] == feed_id("secret-key-1")
    assert after["moved_from"] == BOOKING.start_at and after["start"] == "2026-12-12T16:00:00+00:00"


def test_hide_blanks_one_rows_details(store: Store) -> None:
    store.save_booking(replace(BOOKING, summary="Furnace blowing cold air"))

    assert hide(store, feed_id("secret-key-1")) is True
    assert store.booking_by_key("secret-key-1").summary == ""
    assert hide(store, "nothere") is False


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
