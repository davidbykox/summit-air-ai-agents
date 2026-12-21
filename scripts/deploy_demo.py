"""Puts one client's demo on the phone: its own Retell prompt, agent and number.

    uv run python -m scripts.deploy_demo <slug> [--buy-number] [--dry-run]

Run by .github/workflows/deploy-demo.yml with the repo's Retell secrets. The first run for a
client copies Summit Air's Retell LLM and agent (voice, tools, MCP link) with the client's
prompt; later runs only refresh the prompt and the number. A number is bought only with
--buy-number, and its E.164 form is written into clients/<slug>.yaml, which is how the server
knows whose line a call rang. Deploy the server after that, so it reads the new number."""

import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx

from booking_core.settings import load_settings
from prompt.build_prompt import render

RETELL_URL = "https://api.retellai.com"
CLIENTS_DIR = Path(__file__).parent.parent / "clients"
VOICE = "voice.md.j2"
# Fields Retell fills in itself: copying them would ask it to make a second one of each.
LLM_OWN = {"llm_id", "version", "last_modification_timestamp", "is_published"}
AGENT_OWN = {"agent_id", "version", "last_modification_timestamp", "is_published", "response_engine"}
DEFAULT_AREA_CODE = 212
AGENT_PAGE = 1000


@dataclass(frozen=True)
class Deployed:
    agent_id: str
    number: str
    created: bool


def wire(call: str, name: str) -> str:
    return f"/{call}/{name}"


def without(data: Mapping[str, object], own: set[str]) -> dict[str, object]:
    return {key: value for key, value in data.items() if key not in own}


def set_demo_number(path: Path, number: str) -> None:
    """Writes demo_number into the file as text, so its comments stay."""
    text = path.read_text(encoding="utf-8")
    line = f'demo_number: "{number}"'
    if re.search(r"^demo_number:.*$", text, flags=re.MULTILINE):
        text = re.sub(r"^demo_number:.*$", line, text, flags=re.MULTILINE)
    else:
        text = text.rstrip("\n") + "\n" + line + "\n"
    path.write_text(text, encoding="utf-8")


def area_code(number: str) -> int:
    match = re.fullmatch(r"\+1(\d{3})\d{7}", number)
    return int(match.group(1)) if match else DEFAULT_AREA_CODE


def find_agent(retell: httpx.Client, name: str) -> dict | None:
    """The voice agent with this name, or None. Retell's paged agent list (POST /v2/list-agents)
    gives only ids and names, so the caller reads the agent itself for its LLM."""
    key = None
    while True:
        params: dict[str, object] = {"limit": AGENT_PAGE} | ({"pagination_key": key} if key else {})
        reply = retell.post("/v2/list-agents", params=params, json={})
        reply.raise_for_status()
        page = reply.json()
        for agent in page.get("items", []):
            if agent.get("agent_name") == name and agent.get("channel", "voice") == "voice":
                return agent
        key = page.get("pagination_key")
        if not page.get("has_more") or not key:
            return None


def deploy(
    slug: str, path: Path, env: Mapping[str, str], retell: httpx.Client, buy_number: bool
) -> Deployed:
    settings = load_settings(path)  # a bad file stops here, before any call
    if not settings.demo_number and not buy_number:
        raise ValueError(f"{path.name} has no demo_number: run again with buy_number")
    prompt = render(settings, VOICE)
    name = f"demo-{slug}"

    def get(call: str, item: str) -> dict:
        reply = retell.get(wire(call, item))
        reply.raise_for_status()
        return reply.json()

    def send(method: str, url: str, body: dict) -> dict:
        reply = retell.request(method, url, json=body)
        reply.raise_for_status()
        return reply.json()

    found = find_agent(retell, name)
    if found:
        agent_id = found["agent_id"]
        llm_id = get("get-agent", agent_id)["response_engine"]["llm_id"]
        send("PATCH", wire("update-retell-llm", llm_id), {"general_prompt": prompt})
    else:
        base_agent = get("get-agent", env["RETELL_AGENT_ID"])
        base_llm = get("get-retell-llm", base_agent["response_engine"]["llm_id"])
        llm = send("POST", "/create-retell-llm", without(base_llm, LLM_OWN) | {"general_prompt": prompt})
        engine = {"type": "retell-llm", "llm_id": llm["llm_id"]}
        agent = send(
            "POST",
            "/create-agent",
            without(base_agent, AGENT_OWN) | {"agent_name": name, "response_engine": engine},
        )
        agent_id = agent["agent_id"]

    number = settings.demo_number
    if number:
        send("PATCH", wire("update-phone-number", number), {"inbound_agent_id": agent_id})
    else:
        own = get("get-phone-number", env["RETELL_PHONE_NUMBER"])
        bought = send(
            "POST",
            "/create-phone-number",
            {
                "inbound_agent_id": agent_id,
                "inbound_webhook_url": own["inbound_webhook_url"],
                "area_code": area_code(env["RETELL_PHONE_NUMBER"]),
                "nickname": name,
            },
        )
        number = bought["phone_number"]
        set_demo_number(path, number)
    return Deployed(agent_id, number, created=found is None)


def main(args: list[str], env: Mapping[str, str], clients_dir: Path = CLIENTS_DIR) -> int:
    flags = {arg for arg in args if arg.startswith("--")}
    names = [arg for arg in args if not arg.startswith("--")]
    if len(names) != 1 or flags - {"--buy-number", "--dry-run"}:
        print("usage: python -m scripts.deploy_demo <slug> [--buy-number] [--dry-run]", file=sys.stderr)
        return 2
    slug = names[0]
    path = clients_dir / f"{slug}.yaml"
    if not path.is_file():
        print(f"no client {slug!r}: expected {path}", file=sys.stderr)
        return 1
    try:
        settings = load_settings(path)
    except ValueError as error:
        print(f"{path.name}: {error}", file=sys.stderr)
        return 1
    if "--dry-run" in flags:
        print(f"dry run: {slug} ({settings.company}), prompt {len(render(settings, VOICE))} characters")
        return 0
    headers = {"Authorization": f"Bearer {env['RETELL_API_KEY']}"}
    with httpx.Client(base_url=RETELL_URL, headers=headers, timeout=30) as retell:
        done = deploy(slug, path, env, retell, "--buy-number" in flags)
    print(f"{slug}: agent {done.agent_id}, number {done.number}, {'created' if done.created else 'updated'}")
    if output := env.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as file:
            file.write(f"demo_number={done.number}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], os.environ))
