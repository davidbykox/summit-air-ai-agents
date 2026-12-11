from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from booking_core.settings import VoiceLimits
from booking_core.store import Store, Tokens
from server import create_app, load_config
from tests.unit.test_server import ENV, HOST, empty_calendar
from voice_line.limits import allow_call

NOW = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
KEY = b"k" * 32
LIMITS = VoiceLimits(calls_per_number_per_day=3, calls_per_day=5)
ME, YOU = "+12125550101", "+12125550102"


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "app.db")


def test_a_number_gets_three_calls_a_day_then_is_refused(store: Store) -> None:
    assert [allow_call(store, KEY, ME, NOW, LIMITS) for _ in range(4)] == [True, True, True, False]
    assert allow_call(store, KEY, YOU, NOW, LIMITS)


def test_the_number_is_free_again_after_24_hours(store: Store) -> None:
    for _ in range(3):
        allow_call(store, KEY, ME, NOW, LIMITS)
    assert allow_call(store, KEY, ME, NOW + timedelta(hours=24, minutes=1), LIMITS)


def test_all_callers_together_stop_at_the_daily_total(store: Store) -> None:
    numbers = [f"+1212555{n:04d}" for n in range(7)]
    assert [allow_call(store, KEY, n, NOW, LIMITS) for n in numbers] == [True] * 5 + [False] * 2


def test_a_hidden_number_counts_only_toward_the_daily_total(store: Store) -> None:
    assert all(allow_call(store, KEY, None, NOW, LIMITS) for _ in range(5))
    assert not allow_call(store, KEY, None, NOW, LIMITS)


def test_the_database_never_holds_the_phone_number(store: Store) -> None:
    allow_call(store, KEY, ME, NOW, LIMITS)
    rows = store.db.execute("SELECT * FROM inbound_calls").fetchall()
    assert rows and ME not in str(rows) and "2125550101" not in str(rows)


def test_a_refused_call_is_not_counted(store: Store) -> None:
    for _ in range(6):
        allow_call(store, KEY, ME, NOW, LIMITS)
    assert store.db.execute("SELECT COUNT(*) FROM inbound_calls").fetchone()[0] == 3


TOKEN = "t" * 24


def inbound_client(tmp_path: Path, token: str | None) -> TestClient:
    env = ENV | {"DB_PATH": str(tmp_path / "app.db"), "VOICE_LINE": "1"}
    config = load_config(env | ({"VOICE_INBOUND_TOKEN": token} if token else {}))
    Store(config.db_path).save_tokens(Tokens("access", "refresh", 4_000_000_000))
    http = httpx.AsyncClient(transport=httpx.MockTransport(empty_calendar))
    return TestClient(create_app(config, http), base_url=f"https://{HOST}")


def payload(number: str) -> dict:
    return {"event": "call_inbound", "call_inbound": {"from_number": number, "to_number": "+19145042784"}}


def test_the_webhook_lets_three_calls_in_then_says_reject(tmp_path: Path) -> None:
    with inbound_client(tmp_path, TOKEN) as client:
        url = f"/retell/inbound/{TOKEN}"
        answers = [client.post(url, json=payload(ME)).json() for _ in range(4)]
    assert answers[:3] == [{"call_inbound": {}}] * 3
    assert answers[3] == {"call_inbound": {"reject": True}}


def test_the_webhook_needs_the_secret_in_its_address(tmp_path: Path) -> None:
    with inbound_client(tmp_path, TOKEN) as client:
        assert client.post("/retell/inbound/wrong", json=payload(ME)).status_code == 401


def test_without_a_token_there_is_no_webhook(tmp_path: Path) -> None:
    with inbound_client(tmp_path, None) as client:
        assert client.post("/retell/inbound/anything", json=payload(ME)).status_code == 401


def test_a_garbled_body_is_let_through(tmp_path: Path) -> None:
    with inbound_client(tmp_path, TOKEN) as client:
        reply = client.post(f"/retell/inbound/{TOKEN}", content=b"not json")
    assert reply.json() == {"call_inbound": {}}


def test_a_flat_body_is_counted_too(tmp_path: Path) -> None:
    with inbound_client(tmp_path, TOKEN) as client:
        url = f"/retell/inbound/{TOKEN}"
        answers = [client.post(url, json={"from_number": ME}).json() for _ in range(4)]
    assert answers[3] == {"call_inbound": {"reject": True}}


def test_each_inbound_call_is_logged_without_the_number(tmp_path: Path, caplog) -> None:
    with caplog.at_level("INFO"), inbound_client(tmp_path, TOKEN) as client:
        for _ in range(4):
            client.post(f"/retell/inbound/{TOKEN}", json=payload(ME))
    lines = [r.getMessage() for r in caplog.records if "inbound call" in r.getMessage()]
    assert lines == ["inbound call let in"] * 3 + ["inbound call rejected"]
    assert ME not in caplog.text
