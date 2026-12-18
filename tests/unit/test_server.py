import asyncio
import base64
import json
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from booking_core.results import Outcome, audited, ok
from booking_core.settings import load_settings
from booking_core.slots import Slot, sign
from booking_core.store import CampaignContact, Store, Tokens
from booking_core.tools import VOICE_TOOLS
from reactivation.ghl import FIELDS
from scripts.demo_state import DemoState, save_demo_state
from server import Config, create_app, load_config

HOST = "demo.fly.test"
SECRET = "s" * 40
BEARER = {"Authorization": f"Bearer {SECRET}"}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}
ENV = {
    "PUBLIC_HOST": HOST,
    "MCP_CLIENT_ID": "ghl",
    "MCP_CLIENT_SECRET": SECRET,
    "SLOT_SIGNING_KEY": "ab" * 32,
    "JOBBER_CLIENT_ID": "client-id",
    "JOBBER_CLIENT_SECRET": "client-secret",
    "JOBBER_API_VERSION": "2026-09-25",
}


def basic(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def empty_calendar(request: httpx.Request) -> httpx.Response:
    page = {"endCursor": None, "hasNextPage": False}
    return httpx.Response(200, json={"data": {"scheduledItems": {"nodes": [], "pageInfo": page}}})


@pytest.fixture
def sent() -> list[httpx.Request]:
    """Every request the server made to Jobber."""
    return []


@pytest.fixture
def client(tmp_path: Path, sent: list[httpx.Request]) -> Iterator[TestClient]:
    config = load_config(ENV | {"DB_PATH": str(tmp_path / "app.db")})
    Store(config.db_path).save_tokens(Tokens("access", "refresh", 4_000_000_000))

    def jobber(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return empty_calendar(request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(jobber))
    with TestClient(create_app(config, http), base_url=f"https://{HOST}") as test_client:
        yield test_client


def voice_client(tmp_path: Path, handler) -> Iterator[TestClient]:
    config = load_config(ENV | {"VOICE_LINE": "1", "DB_PATH": str(tmp_path / "app.db")})
    Store(config.db_path).save_tokens(Tokens("access", "refresh", 4_000_000_000))
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with TestClient(create_app(config, http), base_url=f"https://{HOST}") as test_client:
        yield test_client


@pytest.fixture
def voice(tmp_path: Path, sent: list[httpx.Request]) -> Iterator[TestClient]:
    def jobber(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return empty_calendar(request)

    yield from voice_client(tmp_path, jobber)


def rpc(client: TestClient, method: str, params: dict) -> dict:
    request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    response = client.post("/mcp", json=request, headers=MCP_HEADERS | BEARER)
    assert response.status_code == 200, response.text
    data = next(line for line in response.text.splitlines() if line.startswith("data: {"))
    return json.loads(data.removeprefix("data: "))["result"]


def call(client: TestClient, tool: str, **arguments: object) -> dict:
    result = rpc(client, "tools/call", {"name": tool, "arguments": arguments})
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def test_the_voice_line_lists_only_its_own_tools(voice: TestClient) -> None:
    names = {tool["name"] for tool in rpc(voice, "tools/list", {})["tools"]}

    assert names == VOICE_TOOLS
    assert {"who_am_i", "cancel_visit"} <= names


def test_the_phone_only_tools_are_not_on_the_other_lines(client: TestClient) -> None:
    names = {tool["name"] for tool in rpc(client, "tools/list", {})["tools"]}

    assert not {"who_am_i", "cancel_visit"} & names


def test_moving_through_the_voice_line_needs_a_booking_of_this_caller(
    voice: TestClient, sent: list[httpx.Request]
) -> None:
    settings = load_settings(Path(__file__).parents[2] / "settings.yaml")
    start = datetime.now(settings.tz) + timedelta(days=2)
    slot = Slot(start, start + timedelta(minutes=90), settings.staff.techs[0], "repair")
    slot_id = sign(slot, "call-1", bytes.fromhex(ENV["SLOT_SIGNING_KEY"]), datetime.now(UTC), settings)

    reply = call(voice, "reschedule_visit", lead_id="call-1", slot_id=slot_id)

    assert reply["error"] == "CANNOT_MOVE"
    assert not any(b"mutation" in request.content for request in sent)


def test_voice_clients_are_made_without_email(tmp_path: Path) -> None:
    bodies: list[dict] = []
    node = {
        "id": "c1",
        "isArchived": False,
        "phones": [{"number": "+12125550100"}],
        "emails": [],
        "clientProperties": {
            "nodes": [{"id": "p1", "address": {"street": "42 Elmwood", "postalCode": "10001"}}],
            "pageInfo": {"hasNextPage": False},
        },
    }

    def jobber(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "clientCreate" in body["query"]:
            return httpx.Response(
                200, json={"data": {"clientCreate": {"client": node, "userErrors": []}}}
            )
        page = {"endCursor": None, "hasNextPage": False}
        return httpx.Response(200, json={"data": {"clients": {"nodes": [], "pageInfo": page}}})

    for voice_app in voice_client(tmp_path, jobber):
        reply = call(
            voice_app,
            "find_or_create_caller",
            lead_id="call-1",
            first_name="Sam",
            last_name="Tester",
            phone="212-555-0100",
            street="42 Elmwood",
            zip="10001",
        )

    assert reply["ok"]
    create = next(b for b in bodies if "clientCreate" in b["query"])
    assert create["variables"]["input"]["emails"] == []
    assert not any("@" in json.dumps(b["variables"]) for b in bodies)


@pytest.mark.parametrize("flag", ["RELEASE_HOURLY", "N8N_BRIDGE"])
def test_the_voice_line_will_not_start_with_anything_that_messages(flag: str) -> None:
    env = ENV | {"VOICE_LINE": "1", flag: "1", "GHL_API_TOKEN": "t", "GHL_LOCATION_ID": "l"}

    with pytest.raises(ValueError, match="VOICE_LINE"):
        load_config(env)


@pytest.mark.parametrize("lead_id", ["", "{{call.id}}", "{call_id}", "{{system__call_id}}"])
def test_a_template_lead_id_is_refused(voice: TestClient, lead_id: str) -> None:
    reply = call(voice, "find_open_times", lead_id=lead_id, visit_type="repair", zip="10001")

    assert reply["error"] == "BAD_INPUT"


@pytest.mark.parametrize("zip_text", ["1 0 0 0 1", "one zero zero zero one", "10 001"])
def test_a_spoken_zip_is_never_out_of_area(voice: TestClient, zip_text: str) -> None:
    reply = call(voice, "check_service_area", lead_id="call-1", zip=zip_text)

    assert reply.get("in_area") is not False


def test_healthz_is_open(client: TestClient) -> None:
    response = client.get("/healthz")

    assert (response.status_code, response.text) == (200, "ok")


def deep_client(tmp_path: Path, handler) -> Iterator[TestClient]:
    config = load_config(ENV | {"DB_PATH": str(tmp_path / "app.db")})
    Store(config.db_path).save_tokens(Tokens("access", "refresh", 4_000_000_000))
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with TestClient(create_app(config, http), base_url=f"https://{HOST}") as test_client:
        yield test_client


def test_deep_health_reads_jobber(tmp_path: Path) -> None:
    sent: list[httpx.Request] = []

    def jobber(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"data": {"users": {"nodes": [{"id": "u1"}]}}})

    for client in deep_client(tmp_path, jobber):
        response = client.get("/healthz/deep", headers=BEARER)

    assert (response.status_code, response.text) == (200, "ok")
    assert len(sent) == 1 and b"users" in sent[0].content


def test_deep_health_is_503_when_jobber_refuses_the_login(tmp_path: Path) -> None:
    def jobber(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/token"):
            return httpx.Response(401, json={"error": "invalid_grant"})
        return httpx.Response(401, json={"error": "secret account detail"})

    for client in deep_client(tmp_path, jobber):
        response = client.get("/healthz/deep", headers=BEARER)

    assert response.status_code == 503
    assert response.text.startswith("jobber: ")
    assert "secret" not in response.text


def test_deep_health_needs_the_token(tmp_path: Path) -> None:
    sent: list[httpx.Request] = []

    def jobber(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(500)

    for client in deep_client(tmp_path, jobber):
        response = client.get("/healthz/deep")

    assert response.status_code == 401
    assert not sent


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Bearer {SECRET}x"},
        {"Authorization": SECRET},
        basic("ghl", SECRET),  # Basic is for /log only
        {"Authorization": "Bearer é".encode("latin-1")},
    ],
)
@pytest.mark.parametrize("path", ["/mcp", "/mcp/", "/anything-else"])
def test_without_the_token_everything_is_401(
    client: TestClient, sent: list[httpx.Request], path: str, headers: dict
) -> None:
    response = client.post(path, json={}, headers=MCP_HEADERS | headers)

    assert response.status_code == 401
    assert not sent


def test_exactly_the_nine_tools_are_listed(client: TestClient) -> None:
    tools = rpc(client, "tools/list", {})["tools"]

    assert sorted(tool["name"] for tool in tools) == [
        "book_estimate",
        "book_reconfirm_visit",
        "book_visit",
        "check_service_area",
        "close_lost",
        "find_open_times",
        "find_or_create_client",
        "get_quote",
        "my_visits",
    ]
    assert all(tool["description"] for tool in tools)


@pytest.mark.parametrize(
    ("zip_text", "reply"),
    [
        ("10001-1234", {"ok": True, "in_area": True}),
        ("90210", {"ok": True, "in_area": False}),
        ("{{contact.zip}}", {"ok": False, "error": "BAD_INPUT"}),  # not "out of area"
    ],
)
def test_check_service_area(client: TestClient, zip_text: str, reply: dict) -> None:
    assert call(client, "check_service_area", lead_id="lead-1", zip=zip_text) == reply


def test_times_are_offered_from_jobbers_calendar(
    client: TestClient, sent: list[httpx.Request]
) -> None:
    reply = call(
        client, "find_open_times", lead_id="lead-1", visit_type="repair", zip="10001"
    )

    assert reply["ok"] and len(reply["slots"]) == 2
    assert sent


@pytest.mark.parametrize(
    "tool",
    [
        "check_service_area",
        "find_or_create_client",
        "find_open_times",
        "book_visit",
        "book_estimate",
        "get_quote",
        "book_reconfirm_visit",
        "close_lost",
        "my_visits",
    ],
)
def test_an_empty_call_is_refused_before_jobber(
    client: TestClient, sent: list[httpx.Request], tool: str
) -> None:
    # GHL calls a tool with no arguments when the connector is added.
    result = rpc(client, "tools/call", {"name": tool, "arguments": {}})

    assert result["isError"]
    assert json.loads(result["content"][0]["text"])["error"] == "BAD_INPUT"
    assert not sent
    assert f"<td>{tool}</td>" in client.get("/log", headers=basic("ghl", SECRET)).text


def test_rejected_arguments_are_named_but_never_echoed(client: TestClient) -> None:
    arguments = {"lead_id": "lead-1", "street": "42 Elmwood", "zip": 10001}

    result = rpc(client, "tools/call", {"name": "find_or_create_client", "arguments": arguments})

    reply = json.loads(result["content"][0]["text"])
    assert reply["fields"] == ["first_name", "last_name", "phone", "zip"]
    assert "Elmwood" not in result["content"][0]["text"]
    assert "lead-1" in client.get("/log", headers=basic("ghl", SECRET)).text


def test_a_gas_message_never_reaches_jobber(
    client: TestClient, sent: list[httpx.Request]
) -> None:
    reply = call(
        client,
        "book_visit",
        lead_id="lead-1",
        client_id="c",
        property_id="p",
        slot_id="x",
        issue_summary="I smell gas by the furnace",
    )

    assert reply["error"] == "SAFETY_BLOCK"
    assert not sent


def test_the_log_page_shows_escaped_redacted_rows(client: TestClient) -> None:
    call(client, "check_service_area", zip="<script>x</script> 212-555-0188", lead_id="lead-1")

    response = client.get("/log", headers=basic("ghl", SECRET))

    assert response.status_code == 200
    assert "check_service_area" in response.text and "lead-1" in response.text
    assert "&lt;script&gt;" in response.text and "<script>" not in response.text
    assert "555-0188" not in response.text
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("headers", [{}, BEARER, basic("ghl", "wrong"), basic("x", SECRET)])
def test_the_log_page_asks_a_browser_to_log_in(client: TestClient, headers: dict) -> None:
    response = client.get("/log", headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Basic ")


def test_unknown_host_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/mcp", json={}, headers=MCP_HEADERS | BEARER | {"Host": "evil.test"}
    )

    assert response.status_code == 421


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MCP_CLIENT_ID", ""),
        ("MCP_CLIENT_ID", "a:b"),  # Basic splits at the first colon
        ("MCP_CLIENT_SECRET", ""),
        ("MCP_CLIENT_SECRET", "short-secret"),
        ("MCP_CLIENT_SECRET", "é" * 40),
        ("SLOT_SIGNING_KEY", ""),
        ("SLOT_SIGNING_KEY", "ab" * 31),
        ("SLOT_SIGNING_KEY", "not-hex" * 10),
        ("JOBBER_CLIENT_ID", ""),
        ("JOBBER_API_VERSION", ""),
    ],
)
def test_the_server_will_not_start_with_a_missing_or_weak_secret(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=name) as raised:
        load_config(ENV | {name: value})

    assert not value or value not in str(raised.value)


def test_the_hourly_release_is_off_unless_asked_for() -> None:
    assert load_config(ENV).release_ghl is None
    assert load_config(ENV | {"RELEASE_HOURLY": "0"}).release_ghl is None

    asked = ENV | {"RELEASE_HOURLY": "1", "GHL_API_TOKEN": "ghl-token", "GHL_LOCATION_ID": "loc"}

    config = load_config(asked)
    assert config.release_ghl == ("ghl-token", "loc")
    assert "ghl-token" not in repr(config)
    for name in ("GHL_API_TOKEN", "GHL_LOCATION_ID"):
        with pytest.raises(ValueError, match=name):
            load_config(asked | {name: ""})


def test_config_hides_its_secrets_when_printed() -> None:
    config: Config = load_config(ENV)

    assert SECRET not in repr(config) and "client-secret" not in repr(config)


def test_a_shutdown_waits_for_the_hourly_runs_token_refresh(tmp_path: Path) -> None:
    asked = {"RELEASE_HOURLY": "1", "GHL_API_TOKEN": "ghl-token", "GHL_LOCATION_ID": "loc"}
    config = load_config(ENV | asked | {"DB_PATH": str(tmp_path / "app.db")})
    store = Store(config.db_path)
    store.save_tokens(Tokens("old-access", "old-refresh", 0))
    store.save_campaign(
        CampaignContact("c", "client", "q", "stale_quote", 1.0, "2026-11-29T09:00:00-05:00")
    )
    refreshing = threading.Event()

    async def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/opportunities/pipelines":
            stages = [{"id": name, "name": name} for name in ("Queued", "Won")]
            return httpx.Response(
                200, json={"pipelines": [{"id": "p", "name": "Reactivation", "stages": stages}]}
            )
        if path == "/locations/loc/customFields":
            fields = [{"id": key, "fieldKey": f"contact.{key}"} for key in FIELDS]
            return httpx.Response(200, json={"customFields": fields})
        if path == "/api/oauth/token":
            refreshing.set()
            await asyncio.sleep(0.3)  # Jobber has rotated; the reply is on its way
            body = {"access_token": "new-access", "refresh_token": "new-refresh"}
            return httpx.Response(200, json=body)
        return httpx.Response(500, json={})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    with TestClient(create_app(config, http)):
        assert refreshing.wait(5)

    assert Store(config.db_path).tokens().refresh_token == "new-refresh"


def test_a_caller_hanging_up_does_not_stop_the_work_or_its_audit_row(tmp_path: Path) -> None:
    store = Store(tmp_path / "app.db")

    async def run() -> None:
        release = asyncio.Event()

        async def slow() -> Outcome:
            await release.wait()
            return ok("booked")

        call = asyncio.create_task(audited(store, "book_visit", "lead-1", {}, slow()))
        await asyncio.sleep(0)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        release.set()
        await asyncio.sleep(0.05)

    asyncio.run(run())

    assert store.audit_rows()[0]["decision"] == "booked"


def test_a_crash_is_audited_and_answered(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    store = Store(tmp_path / "app.db")

    async def crash(customer_phone: str) -> None:
        raise KeyError(customer_phone)

    work = crash("-".join(["212", "555", "0188"]))
    reply = asyncio.run(audited(store, "book_visit", "lead-1", {}, work))

    assert reply == {"ok": False, "error": "UPSTREAM_DOWN"}
    assert store.audit_rows()[0]["decision"] == "server error: KeyError"
    assert "crash" in caplog.text and "555-0188" not in caplog.text


def test_a_new_demo_week_moves_the_offered_times_without_a_restart(tmp_path: Path) -> None:
    state = tmp_path / "settings.local.yaml"
    config = load_config(ENV | {"DB_PATH": str(tmp_path / "app.db")})
    config = replace(config, demo_state_path=state)
    Store(config.db_path).save_tokens(Tokens("access", "refresh", 4_000_000_000))
    http = httpx.AsyncClient(transport=httpx.MockTransport(empty_calendar))
    with TestClient(create_app(config, http), base_url=f"https://{HOST}") as client:
        save_demo_state(state, DemoState(week=date(2035, 1, 1)))

        reply = call(client, "find_open_times", lead_id="lead-1", visit_type="repair", zip="10001")

    assert reply["slots"][0]["label"] == "Monday, January 1 at 8:00 AM"


BRIDGE = {"N8N_BRIDGE": "1", "GHL_API_TOKEN": "ghl-token", "GHL_LOCATION_ID": "loc"}


def test_bridge_routes_need_the_bearer_token(tmp_path: Path) -> None:
    config = load_config(ENV | BRIDGE | {"DB_PATH": str(tmp_path / "app.db")})
    with TestClient(create_app(config), base_url=f"https://{HOST}") as bridged:
        for path in ("/n8n/inbound", "/n8n/reply"):
            assert bridged.post(path, json={}).status_code == 401
            assert bridged.post(path, json={}, headers=BEARER).status_code == 400


def test_bridge_is_off_unless_asked_for(client: TestClient) -> None:
    assert client.post("/n8n/inbound", json={}, headers=BEARER).status_code == 404


def test_bridge_needs_the_ghl_token() -> None:
    with pytest.raises(ValueError, match="GHL_API_TOKEN"):
        load_config(ENV | {"N8N_BRIDGE": "1"})


def test_the_bridge_adds_four_actions_with_fixed_values(tmp_path: Path) -> None:
    config = load_config(ENV | BRIDGE | {"DB_PATH": str(tmp_path / "app.db")})
    with TestClient(create_app(config), base_url=f"https://{HOST}") as bridged:
        names = {tool["name"] for tool in rpc(bridged, "tools/list", {})["tools"]}
        refused = rpc(
            bridged,
            "tools/call",
            {"name": "add_tag", "arguments": {"lead_id": "c1", "tag": "ai-paused"}},
        )

    assert {"add_tag", "set_stage", "add_note", "set_reminder_month"} <= names
    assert len(names) == 13
    assert refused["isError"] and "BAD_INPUT" in refused["content"][0]["text"]
