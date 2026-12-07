"""Writes the two n8n workflows from the prompts and the allowlist.

`python -m n8n_edition.build_workflows`, then import the files into n8n again."""

import json
from pathlib import Path

from booking_core.settings import load_settings
from n8n_edition.allowlist import AGENT_TOOLS
from prompt.build_prompt import LEAD, SETTINGS_PATH, render

OUT = Path(__file__).parent / "workflows"
# The server as n8n in Docker reaches it. Change it after importing if yours is elsewhere.
SERVER = "http://host.docker.internal:8000"
MODEL = "openai/gpt-6-sol"
AGENTS = {"lead": ("Lead agent", LEAD), "reactivation": ("Reactivation agent", "reactivation.md.j2")}
# Referenced by id and name only; the secrets stay inside n8n.
HEADER_AUTH = {"id": "YIFOOCLmv43MoSaX", "name": "Header Auth account"}
OPENROUTER = {"id": "uffKvekSMoJuhAQG", "name": "OpenRouter account"}
# GHL's Webhook action nests custom values under customData.
INBOUND_BODY = (
    "={{ JSON.stringify({"
    " contact_id: $json.body.customData?.contact_id ?? $json.body.contact_id,"
    " text: $json.body.customData?.text ?? $json.body.text ?? '' }) }}"
)
REPLY_BODY = (
    "={{ JSON.stringify({"
    " contact_id: $('Inbound').item.json.contact.id,"
    " message_id: $('Inbound').item.json.message_id,"
    " text: $json.output }) }}"
)
LAST_MESSAGE = (
    "={{ $json.history.split(String.fromCharCode(10))"
    ".filter(line => line.startsWith('Customer: ')).pop() }}"
)


def node(name: str, kind: str, version: float, x: int, y: int, **rest: object) -> dict:
    return {
        "id": name.lower().replace(" ", "-"),
        "name": name,
        "type": kind,
        "typeVersion": version,
        "position": [x, y],
        **rest,
    }


def post(name: str, path: str, body: str, x: int) -> dict:
    parameters = {
        "method": "POST",
        "url": SERVER + path,
        "authentication": "genericCredentialType",
        "genericAuthType": "httpHeaderAuth",
        "sendBody": True,
        "specifyBody": "json",
        "jsonBody": body,
        "options": {},
    }
    return node(
        name,
        "n8n-nodes-base.httpRequest",
        4.2,
        x,
        0,
        parameters=parameters,
        credentials={"httpHeaderAuth": HEADER_AUTH},
    )


def workflow(agent: str) -> dict:
    title, template = AGENTS[agent]
    system = "=" + render(load_settings(SETTINGS_PATH), template, host="n8n")
    condition = {
        "id": "may-reply",
        "leftValue": "={{ $json.reply }}",
        "rightValue": "",
        "operator": {"type": "boolean", "operation": "true", "singleValue": True},
    }
    conditions = {
        "options": {"caseSensitive": True, "typeValidation": "strict", "version": 2},
        "conditions": [condition],
        "combinator": "and",
    }
    nodes = [
        node(
            "Webhook",
            "n8n-nodes-base.webhook",
            2,
            0,
            0,
            webhookId=f"summit-{agent}",
            parameters={
                "httpMethod": "POST",
                "path": f"summit-{agent}",
                "authentication": "headerAuth",
                "responseMode": "onReceived",
                "options": {},
            },
            credentials={"httpHeaderAuth": HEADER_AUTH},
        ),
        post("Inbound", "/n8n/inbound", INBOUND_BODY, 220),
        node(
            "May reply",
            "n8n-nodes-base.if",
            2.2,
            440,
            0,
            parameters={"conditions": conditions, "options": {}},
        ),
        node(
            "AI Agent",
            "@n8n/n8n-nodes-langchain.agent",
            3.1,
            660,
            0,
            parameters={
                "promptType": "define",
                "text": LAST_MESSAGE,
                "options": {"systemMessage": system, "maxIterations": 15},
            },
        ),
        node(
            "Model",
            "@n8n/n8n-nodes-langchain.lmChatOpenRouter",
            1,
            600,
            220,
            parameters={"model": MODEL, "options": {}},
            credentials={"openRouterApi": OPENROUTER},
        ),
        node(
            "Booking tools",
            "@n8n/n8n-nodes-langchain.mcpClientTool",
            1.4,
            820,
            220,
            parameters={
                "endpointUrl": SERVER + "/mcp",
                "serverTransport": "httpStreamable",
                "authentication": "headerAuth",
                "include": "selected",
                "includeTools": sorted(AGENT_TOOLS[agent]),
                "options": {},
            },
            credentials={"httpHeaderAuth": HEADER_AUTH},
        ),
        post("Reply", "/n8n/reply", REPLY_BODY, 1020),
    ]

    def to(target: str, kind: str = "main") -> dict:
        return {kind: [[{"node": target, "type": kind, "index": 0}]]}

    return {
        "id": f"summit{agent}"[:16].ljust(16, "0"),
        "name": f"Summit Air - {title}",
        "active": False,
        "settings": {"executionOrder": "v1"},
        "nodes": nodes,
        "connections": {
            "Webhook": to("Inbound"),
            "Inbound": to("May reply"),
            "May reply": to("AI Agent"),
            "AI Agent": to("Reply"),
            "Model": to("AI Agent", "ai_languageModel"),
            "Booking tools": to("AI Agent", "ai_tool"),
        },
    }


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for agent in AGENTS:
        text = json.dumps(workflow(agent), indent=2) + chr(10)
        (OUT / f"{agent}.json").write_text(text, encoding="utf-8", newline=chr(10))
