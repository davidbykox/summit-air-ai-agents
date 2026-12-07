import json
from pathlib import Path

import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from booking_core.settings import load_settings
from booking_core.store import Store
from n8n_edition.bridge import routes
from scripts.ghl import Ghl

SETTINGS = load_settings(Path(__file__).parents[2] / "settings.yaml")
ASK = {"contact_id": "c1", "text": "Can you do Tuesday?"}
ANSWER = {"contact_id": "c1", "message_id": "m1", "text": "Yes.\nTuesday <9:00> works."}


class FakeGhl:
    def __init__(self) -> None:
        self.contact = {"id": "c1", "firstName": "Dana", "postalCode": "10001", "tags": []}
        # Newest first, as GHL lists them.
        self.messages = [
            {"id": "a1", "messageType": "TYPE_ACTIVITY_CONTACT", "direction": "outbound"},
            {"id": "m1", "direction": "inbound", "body": "<p>Can you do Tuesday?</p>"},
            {"id": "n1", "messageType": "TYPE_INTERNAL_COMMENT", "direction": "outbound"},
            {"id": "m0", "direction": "outbound", "body": "Hi Dana"},
        ]
        self.tagged: list[list[str]] = []
        self.sent: list[dict] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/contacts/c1/tags":
            self.tagged.append(json.loads(request.content)["tags"])
            return httpx.Response(201, json={})
        if path == "/locations/loc/customFields":
            ids = {"jobber_client_id": "f1", "jobber_quote_id": "f2", "last_service_date": "f3"}
            fields = [{"fieldKey": f"contact.{key}", "id": i} for key, i in ids.items()]
            return httpx.Response(200, json={"customFields": fields})
        if path == "/contacts/c1":
            return httpx.Response(200, json={"contact": self.contact})
        if path == "/conversations/search":
            return httpx.Response(200, json={"conversations": [{"id": "v1"}]})
        if path == "/conversations/v1/messages":
            return httpx.Response(200, json={"messages": {"messages": self.messages}})
        if path == "/conversations/messages":
            self.sent.append(json.loads(request.content))
            return httpx.Response(201, json={"messageId": "out-1"})
        return httpx.Response(404, json={})


@pytest.fixture
def ghl() -> FakeGhl:
    return FakeGhl()


@pytest.fixture
def bridge(tmp_path: Path, ghl: FakeGhl) -> TestClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(ghl.handle))
    store = Store(tmp_path / "app.db")
    return TestClient(Starlette(routes=routes(Ghl(http, "token", "loc"), store, SETTINGS)))


def test_inbound_open_contact_returns_history(bridge: TestClient) -> None:
    reply = bridge.post("/n8n/inbound", json=ASK).json()

    assert (reply["reply"], reply["reason"], reply["message_id"]) == (True, "ok", "m1")
    assert reply["history"] == "Summit Air: Hi Dana\nCustomer: Can you do Tuesday?"
    assert reply["contact"] == {
        "id": "c1",
        "first_name": "Dana",
        "last_name": "",
        "phone": "",
        "email": "",
        "address1": "",
        "postal_code": "10001",
        "jobber_client_id": "",
        "jobber_quote_id": "",
        "last_service_date": "",
    }


def test_inbound_hazard_tags_emergency(bridge: TestClient, ghl: FakeGhl) -> None:
    reply = bridge.post("/n8n/inbound", json=ASK | {"text": "I think gas leaked"}).json()

    assert (reply["reply"], reply["reason"]) == (False, "hazard")
    assert ghl.tagged == [["emergency"]]


def ask(bridge: TestClient, **changed: object) -> dict:
    return bridge.post("/n8n/inbound", json=ASK | changed).json()


def answer(bridge: TestClient, **changed: object) -> dict:
    return bridge.post("/n8n/reply", json=ANSWER | changed).json()


def test_reply_twice_sends_once(bridge: TestClient, ghl: FakeGhl) -> None:
    ask(bridge)

    assert answer(bridge) == {"sent": True, "reason": "ok"}
    assert answer(bridge) == {"sent": False, "reason": "already-replied"}
    assert ask(bridge)["reason"] == "already-replied"  # the webhook, sent again later
    assert ghl.sent == [
        {
            "type": "Email",
            "subType": "Email",
            "status": "pending",
            "contactId": "c1",
            "subject": "Re: your request",
            "html": "<p>Yes.<br>Tuesday &lt;9:00&gt; works.</p>",
        }
    ]


def test_a_webhook_sent_twice_starts_the_agent_once(bridge: TestClient) -> None:
    """Two runs would book twice: they must be told apart before either has answered."""
    assert ask(bridge)["reply"] is True
    assert ask(bridge)["reason"] == "already-running"


def test_an_id_from_the_caller_is_not_believed(bridge: TestClient, ghl: FakeGhl) -> None:
    assert ask(bridge, message_id="made-up")["message_id"] == "m1"
    assert answer(bridge, message_id="made-up-2") == {"sent": False, "reason": "unknown-message"}
    assert bridge.post("/n8n/reply", json=ANSWER | {"message_id": ""}).status_code == 400
    assert ghl.sent == []


def test_reply_refused_after_takeover(bridge: TestClient, ghl: FakeGhl) -> None:
    ask(bridge)
    ghl.contact["tags"] = ["ai-paused"]

    assert answer(bridge) == {"sent": False, "reason": "tag:ai-paused"}
    assert ghl.sent == []


@pytest.mark.parametrize(
    "direction,text,reason",
    [
        ("outbound", "Staff here, I have it", "answered"),
        ("inbound", "never mind", "superseded"),
        ("inbound", "now I smell gas", "hazard"),
    ],
)
def test_reply_refused_when_the_conversation_moved_on(
    bridge: TestClient, ghl: FakeGhl, direction: str, text: str, reason: str
) -> None:
    ask(bridge)
    ghl.messages.insert(0, {"id": "m2", "direction": direction, "body": text})

    assert answer(bridge) == {"sent": False, "reason": reason}
    assert ghl.sent == []


def test_a_form_lead_is_answered_from_the_forms_message(
    bridge: TestClient, ghl: FakeGhl
) -> None:
    """A form puts the message on the contact, not in the conversation."""
    ghl.messages = []
    ghl.contact["customFields"] = [{"id": SETTINGS.form_message_field, "value": "No heat"}]

    first = ask(bridge, text="No heat")

    assert (first["reply"], first["history"]) == (True, "Customer: No heat")
    assert answer(bridge, message_id=first["message_id"])["sent"] is True


def test_the_forms_message_stays_in_the_history(bridge: TestClient, ghl: FakeGhl) -> None:
    ghl.contact["customFields"] = [{"id": SETTINGS.form_message_field, "value": "No heat"}]

    reply = ask(bridge)

    assert reply["message_id"] == "m1"
    assert reply["history"].splitlines()[0] == "Customer: No heat"


@pytest.mark.parametrize("text", ["<p>I smell&nbsp;gas</p>", "<div>I smell</div><div>gas</div>"])
def test_gas_is_found_inside_html(bridge: TestClient, text: str) -> None:
    assert ask(bridge, text=text)["reason"] == "hazard"


def test_a_message_without_text_is_still_checked(bridge: TestClient) -> None:
    assert ask(bridge, text=None)["reason"] == "ok"


@pytest.mark.parametrize(
    "body",
    [
        ASK | {"contact_id": "../opportunities"},
        ASK | {"contact_id": ""},
        ASK | {"text": 5},
        [ASK],
    ],
)
def test_a_bad_body_never_reaches_ghl(bridge: TestClient, body: object) -> None:
    assert bridge.post("/n8n/inbound", json=body).status_code == 400


def test_an_empty_answer_is_not_sent(bridge: TestClient, ghl: FakeGhl) -> None:
    assert bridge.post("/n8n/reply", json=ANSWER | {"text": " \n"}).status_code == 400
    assert ghl.sent == []


def test_the_campaigns_fields_reach_the_prompt(bridge: TestClient, ghl: FakeGhl) -> None:
    ghl.contact["customFields"] = [{"id": "f1", "value": "client-9"}, {"id": "f2", "value": "q-9"}]

    contact = ask(bridge)["contact"]

    assert (contact["jobber_client_id"], contact["jobber_quote_id"]) == ("client-9", "q-9")


@pytest.mark.parametrize("said", ["NO_REPLY", "NO_REPLY." + chr(10)])
def test_no_reply_is_never_emailed(bridge: TestClient, ghl: FakeGhl, said: str) -> None:
    ask(bridge)

    assert answer(bridge, text=said) == {"sent": False, "reason": "no-reply"}
    assert ghl.sent == []
    assert ask(bridge)["reason"] == "already-replied"


def test_a_ghl_failure_is_a_502(bridge: TestClient) -> None:
    assert bridge.post("/n8n/inbound", json=ASK | {"contact_id": "gone"}).status_code == 502
