import json
import re
from pathlib import Path

import pytest

from booking_core.settings import load_settings
from booking_core.tools import Tools
from n8n_edition.actions import Actions
from n8n_edition.allowlist import AGENT_TOOLS
from prompt.build_prompt import render
from server import SETTINGS_PATH

WORKFLOWS = Path(__file__).parents[2] / "n8n_edition" / "workflows"
PROMPTS = {"lead": "system.md.j2", "reactivation": "reactivation.md.j2"}


def raw(agent: str) -> str:
    return (WORKFLOWS / f"{agent}.json").read_text(encoding="utf-8")


def node(agent: str, kind: str) -> dict:
    return next(n for n in json.loads(raw(agent))["nodes"] if n["type"].endswith(kind))


@pytest.mark.parametrize("agent", PROMPTS)
def test_workflow_tools_match_allowlist(agent: str) -> None:
    parameters = node(agent, ".mcpClientTool")["parameters"]

    assert parameters["include"] == "selected"
    assert set(parameters["includeTools"]) == AGENT_TOOLS[agent]


def test_allowlist_tools_exist() -> None:
    server = [*Tools.all(Tools.__new__(Tools)), *Actions.all(Actions.__new__(Actions))]

    assert set().union(*AGENT_TOOLS.values()) <= {tool.__name__ for tool in server}


@pytest.mark.parametrize("agent", PROMPTS)
def test_workflow_prompt_is_the_current_one(agent: str) -> None:
    """After a change to settings or a template, the workflow must be rebuilt."""
    sent = node(agent, ".agent")["parameters"]["options"]["systemMessage"]

    assert sent == "=" + render(load_settings(SETTINGS_PATH), PROMPTS[agent], host="n8n")


@pytest.mark.parametrize("agent", PROMPTS)
def test_the_public_webhook_asks_for_the_header(agent: str) -> None:
    assert node(agent, ".webhook")["parameters"]["authentication"] == "headerAuth"


@pytest.mark.parametrize("agent", PROMPTS)
def test_workflow_has_no_secrets(agent: str) -> None:
    assert not re.search(r"sk-[A-Za-z0-9]|Bearer [A-Za-z0-9]{8}|pit-[a-f0-9]{8}", raw(agent))
    for each in json.loads(raw(agent))["nodes"]:  # a credential is only referenced
        for reference in each.get("credentials", {}).values():
            assert set(reference) <= {"id", "name"}
