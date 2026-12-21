import json
import re
from pathlib import Path

import httpx
import pytest
import yaml

from scripts.deploy_demo import (
    RETELL_URL,
    Deployed,
    deploy,
    main,
    set_demo_number,
    wire,
)
from server import SETTINGS_PATH

BASE_LLM = {
    "llm_id": "llm-summit",
    "version": 3,
    "last_modification_timestamp": 1,
    "is_published": True,
    "model": "gpt-4.1",
    "general_prompt": "Summit prompt",
    "general_tools": [{"type": "end_call", "name": "end_call"}],
    "mcps": [{"name": "booking", "url": "https://summit-booking.fly.dev/mcp"}],
}
BASE_AGENT = {
    "agent_id": "agent-summit",
    "version": 3,
    "last_modification_timestamp": 1,
    "is_published": True,
    "agent_name": "Summit Air",
    "voice_id": "voice-1",
    "response_engine": {"type": "retell-llm", "llm_id": "llm-summit", "version": 3},
}
BASE_NUMBER = {
    "phone_number": "+12125550123",
    "inbound_webhook_url": "https://summit-booking.fly.dev/retell/inbound/tok",
    "inbound_agent_id": "agent-summit",
}
ENV = {"RETELL_API_KEY": "key", "RETELL_AGENT_ID": "agent-summit", "RETELL_PHONE_NUMBER": "+12125550123"}


class FakeRetell:
    """Retell's API as far as the deploy uses it. Keeps every call it gets."""

    def __init__(self, agents: list[dict] | None = None, page: int = 1000) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []
        self.agents = agents or []
        self.page = page

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.calls.append((request.method, path, body))
        assert request.headers["Authorization"] == "Bearer key"
        if path == "/get-agent/agent-summit":
            return httpx.Response(200, json=BASE_AGENT)
        if path == "/get-retell-llm/llm-summit":
            return httpx.Response(200, json=BASE_LLM)
        if path == "/get-phone-number/+12125550123":
            return httpx.Response(200, json=BASE_NUMBER)
        if path == "/get-agent/agent-new":
            return httpx.Response(200, json={**BASE_AGENT, "agent_id": "agent-new", "agent_name": "demo-hudson-heating",
                                             "response_engine": {"type": "retell-llm", "llm_id": "llm-new"}})
        if request.method == "POST" and path == "/v2/list-agents":
            start = int(request.url.params.get("pagination_key", "0"))
            end = start + self.page
            more = end < len(self.agents)
            page = {"items": self.agents[start:end], "has_more": more}
            return httpx.Response(200, json=page | ({"pagination_key": str(end)} if more else {}))
        if path == "/create-retell-llm":
            return httpx.Response(201, json={**body, "llm_id": "llm-new"})
        if path == "/create-agent":
            return httpx.Response(201, json={**body, "agent_id": "agent-new"})
        if path == "/create-phone-number":
            return httpx.Response(201, json={**body, "phone_number": "+12125550999"})
        if request.method == "PATCH":
            return httpx.Response(200, json=body)
        raise AssertionError(f"unexpected call {request.method} {path}")

    def client(self) -> httpx.Client:
        return httpx.Client(
            transport=httpx.MockTransport(self),
            base_url=RETELL_URL,
            headers={"Authorization": "Bearer key"},
        )


def client_file(folder: Path, **changes: object) -> Path:
    data = yaml.safe_load(SETTINGS_PATH.read_text(encoding="utf-8"))
    data |= {"company": "Hudson Heating & Cooling", "spoken_name": "Hudson Heating"} | changes
    folder.mkdir(exist_ok=True)
    path = folder / "hudson-heating.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_a_new_client_gets_its_own_llm_agent_and_a_bought_number(tmp_path: Path) -> None:
    retell = FakeRetell()
    path = client_file(tmp_path)

    done = deploy("hudson-heating", path, ENV, retell.client(), buy_number=True)

    assert done == Deployed(agent_id="agent-new", number="+12125550999", created=True)
    by_path = {path: body for _, path, body in retell.calls if body}
    llm = by_path["/create-retell-llm"]
    assert "Hudson Heating" in llm["general_prompt"] and "Summit" not in llm["general_prompt"]
    assert llm["mcps"] == BASE_LLM["mcps"] and "llm_id" not in llm and "version" not in llm
    agent = by_path["/create-agent"]
    assert agent["agent_name"] == "demo-hudson-heating"
    assert agent["response_engine"] == {"type": "retell-llm", "llm_id": "llm-new"}
    assert "agent_id" not in agent and agent["voice_id"] == "voice-1"
    number = by_path["/create-phone-number"]
    assert number["inbound_agent_id"] == "agent-new"
    assert number["inbound_webhook_url"] == BASE_NUMBER["inbound_webhook_url"]
    assert number["area_code"] == 212
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["demo_number"] == "+12125550999"


def test_a_second_run_updates_the_prompt_and_buys_nothing(tmp_path: Path) -> None:
    retell = FakeRetell(agents=[{"agent_id": "agent-new", "agent_name": "demo-hudson-heating", "channel": "voice"}])
    path = client_file(tmp_path, demo_number="+12125550999")

    done = deploy("hudson-heating", path, ENV, retell.client(), buy_number=False)

    assert done == Deployed(agent_id="agent-new", number="+12125550999", created=False)
    writes = [(method, path) for method, path, _ in retell.calls if method != "GET" and "list" not in path]
    assert writes == [
        ("PATCH", "/update-retell-llm/llm-new"),
        ("PATCH", "/update-phone-number/+12125550999"),
    ]


def test_the_agent_is_found_on_a_later_page_of_retells_list(tmp_path: Path) -> None:
    others = [{"agent_id": f"agent-{n}", "agent_name": f"other-{n}", "channel": "voice"} for n in range(3)]
    chat_twin = {"agent_id": "agent-chat", "agent_name": "demo-hudson-heating", "channel": "chat"}
    mine = {"agent_id": "agent-new", "agent_name": "demo-hudson-heating", "channel": "voice"}
    retell = FakeRetell(agents=[*others, chat_twin, mine], page=2)
    path = client_file(tmp_path, demo_number="+12125550999")

    done = deploy("hudson-heating", path, ENV, retell.client(), buy_number=False)

    assert done.agent_id == "agent-new" and not done.created
    lists = [call for call in retell.calls if call[1] == "/v2/list-agents"]
    assert len(lists) == 3
    assert all(method != "GET" or "list" not in path for method, path, _ in retell.calls)


def test_a_client_with_no_number_stops_unless_asked_to_buy_one(tmp_path: Path) -> None:
    retell = FakeRetell()
    path = client_file(tmp_path)

    with pytest.raises(ValueError, match="buy_number"):
        deploy("hudson-heating", path, ENV, retell.client(), buy_number=False)
    assert not [call for call in retell.calls if call[0] != "GET"]


def test_a_bad_client_file_stops_before_any_call(tmp_path: Path) -> None:
    retell = FakeRetell()
    path = client_file(tmp_path, service_zips=["1001"])

    with pytest.raises(ValueError, match="service_zips"):
        deploy("hudson-heating", path, ENV, retell.client(), buy_number=True)
    assert retell.calls == []


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("company: X\n", 'company: X\ndemo_number: "+12125550999"\n'),
        ('company: X\ndemo_number: ""\nnext: 1\n', 'company: X\ndemo_number: "+12125550999"\nnext: 1\n'),
        ("company: X", 'company: X\ndemo_number: "+12125550999"\n'),
    ],
)
def test_the_number_is_written_into_the_file_keeping_its_comments(before: str, after: str, tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    path.write_text(before, encoding="utf-8")

    set_demo_number(path, "+12125550999")

    assert path.read_text(encoding="utf-8") == after


def test_wire_urls_are_the_ones_retell_documents() -> None:
    assert re.fullmatch(r"https://api\.retellai\.com", RETELL_URL)
    assert wire("get-agent", "agent-summit") == "/get-agent/agent-summit"


def test_the_command_checks_the_file_first_and_dry_run_calls_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = client_file(tmp_path)

    assert main(["hudson-heating", "--dry-run"], ENV, clients_dir=tmp_path) == 0
    assert "dry run" in capsys.readouterr().out
    assert main(["nobody"], ENV, clients_dir=tmp_path) == 1
    assert "nobody" in capsys.readouterr().err
    assert path.exists()
