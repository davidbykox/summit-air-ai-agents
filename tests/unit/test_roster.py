from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import yaml
from starlette.testclient import TestClient

from booking_core.roster import DEFAULT_SLUG, load_roster
from booking_core.store import Store, Tokens
from server import SETTINGS_PATH, create_app, load_config
from tests.unit.test_server import ENV, HOST, call, empty_calendar

NUMBER = "+12125550199"
TOKEN = "t" * 24


def write_client(folder: Path, slug: str, **changes: object) -> Path:
    data = yaml.safe_load(SETTINGS_PATH.read_text(encoding="utf-8"))
    data |= {
        "company": "Hudson Heating & Cooling",
        "spoken_name": "Hudson Heating",
        "demo_number": NUMBER,
        "service_zips": ["07030", "07302"],
    }
    data |= changes
    folder.mkdir(exist_ok=True)
    path = folder / f"{slug}.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_summit_air_is_the_default_and_a_client_file_adds_a_client(tmp_path: Path) -> None:
    write_client(tmp_path / "clients", "hudson-heating")

    roster = load_roster(SETTINGS_PATH, tmp_path / "clients")

    assert set(roster.by_slug) == {DEFAULT_SLUG, "hudson-heating"}
    assert roster.by_slug[DEFAULT_SLUG].company == "Summit Air HVAC"
    assert roster.slug_for_number(NUMBER) == "hudson-heating"


@pytest.mark.parametrize("number", ["+19998887777", "", None])
def test_an_unknown_or_missing_number_goes_to_summit_air(tmp_path: Path, number: str | None) -> None:
    write_client(tmp_path / "clients", "hudson-heating")

    assert load_roster(SETTINGS_PATH, tmp_path / "clients").slug_for_number(number) == DEFAULT_SLUG


def test_no_clients_folder_means_summit_air_alone(tmp_path: Path) -> None:
    roster = load_roster(SETTINGS_PATH, tmp_path / "missing")

    assert list(roster.by_slug) == [DEFAULT_SLUG]


@pytest.mark.parametrize(
    ("slug", "changes", "message"),
    [
        ("Hudson Heating", {}, "slug"),
        ("summit-air", {}, "reserved"),
        ("hudson", {"demo_number": ""}, "demo_number"),
        ("hudson", {"demo_number": "+12125550123"}, "already"),  # Summit Air's own number below
    ],
)
def test_a_bad_client_file_stops_the_server_from_starting(
    tmp_path: Path, slug: str, changes: dict, message: str
) -> None:
    folder = tmp_path / "clients"
    if message == "already":
        data = yaml.safe_load(SETTINGS_PATH.read_text(encoding="utf-8"))
        data["demo_number"] = "+12125550123"
        own = tmp_path / "own.yaml"
        own.write_text(yaml.safe_dump(data), encoding="utf-8")
        write_client(folder, slug, **changes)
        with pytest.raises(ValueError, match=message):
            load_roster(own, folder)
        return
    write_client(folder, slug, **changes)

    with pytest.raises(ValueError, match=message):
        load_roster(SETTINGS_PATH, folder)


def test_two_clients_cannot_share_a_number(tmp_path: Path) -> None:
    folder = tmp_path / "clients"
    write_client(folder, "one")
    write_client(folder, "two")

    with pytest.raises(ValueError, match="already"):
        load_roster(SETTINGS_PATH, folder)


def test_the_store_remembers_which_client_a_call_belongs_to(tmp_path: Path) -> None:
    store = Store(tmp_path / "app.db")
    now = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    stamp = lambda moment: moment.strftime("%Y-%m-%dT%H:%M:%S")

    store.remember_call_client("call-1", "hudson-heating", stamp(now), stamp(now - timedelta(hours=1)))

    assert store.client_of("call-1") == "hudson-heating"
    assert store.client_of("call-2") == ""
    store.remember_call_client("call-3", "other", stamp(now + timedelta(hours=2)), stamp(now + timedelta(hours=1)))
    assert store.client_of("call-1") == ""


@pytest.fixture
def phone(tmp_path: Path) -> Iterator[TestClient]:
    write_client(tmp_path / "clients", "hudson-heating")
    env = ENV | {"VOICE_LINE": "1", "VOICE_INBOUND_TOKEN": TOKEN, "DB_PATH": str(tmp_path / "app.db")}
    config = replace(load_config(env), clients_dir=tmp_path / "clients")
    Store(config.db_path).save_tokens(Tokens("access", "refresh", 4_000_000_000))
    http = httpx.AsyncClient(transport=httpx.MockTransport(empty_calendar))
    with TestClient(create_app(config, http), base_url=f"https://{HOST}") as client:
        yield client


def ring(client: TestClient, to_number: str, call_id: str) -> None:
    body = {"call_inbound": {"from_number": "+12125550100", "to_number": to_number, "call_id": call_id}}
    reply = client.post(f"/retell/inbound/{TOKEN}", json=body)
    assert reply.json() == {"call_inbound": {}}


def test_a_call_to_a_clients_number_is_answered_with_that_clients_facts(phone: TestClient) -> None:
    ring(phone, NUMBER, "call-hudson")
    ring(phone, "+12125550123", "call-summit")

    assert call(phone, "check_service_area", lead_id="call-hudson", zip="07030")["in_area"] is True
    assert call(phone, "check_service_area", lead_id="call-hudson", zip="10001")["in_area"] is False
    assert call(phone, "check_service_area", lead_id="call-summit", zip="10001")["in_area"] is True
    assert call(phone, "check_service_area", lead_id="call-summit", zip="07030")["in_area"] is False


def test_a_call_the_server_never_saw_ring_is_Summit_Airs(phone: TestClient) -> None:
    assert call(phone, "check_service_area", lead_id="call-unseen", zip="10001")["in_area"] is True
