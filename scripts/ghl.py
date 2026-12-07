"""The GHL calls the demo scripts need, and the base the campaign's calls build on.

Paths and version headers: github.com/GoHighLevel/highlevel-api-docs, apps/contacts.json,
conversations.json and opportunities.json."""

import asyncio
import html
import re
from collections.abc import Awaitable, Callable

import httpx

BASE_URL = "https://services.leadconnectorhq.com"
CONTACTS_VERSION = "2021-07-28"  # opportunities use it too
CONVERSATIONS_VERSION = "2021-04-15"
DEMO_TAG = "demo"
PAGE = 100
THREAD = 20  # messages the n8n agent is shown
ATTEMPTS = 4


class GhlError(Exception):
    """GHL did not do what was asked. Names the call, never the token or the body."""

    def __init__(self, message: str, conversation_id: str | None = None) -> None:
        super().__init__(message)
        self.conversation_id = conversation_id  # the one GHL says the contact already has


def existing_conversation(response: httpx.Response | None) -> str | None:
    """The id GHL sends when it refuses to create a second conversation."""
    try:
        body = response.json()
        if body["canonicalCode"] == "CONVERSATIONS_CONVERSATION_ALREADY_EXISTS":
            return body["conversationId"]
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return None


def plain(body: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", body)).strip()


def dnd_on(contact: dict) -> bool:
    """Whether any channel is blocked: a contact who unsubscribed has one."""
    return bool(contact.get("dnd")) or any(
        channel.get("status") != "inactive"
        for channel in (contact.get("dndSettings") or {}).values()
    )


class Ghl:
    def __init__(
        self,
        http: httpx.AsyncClient,
        token: str,
        location_id: str,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.sleep = sleep
        self.http = http
        self.token = token
        self.location_id = location_id

    async def call(
        self, method: str, path: str, version: str = CONTACTS_VERSION, **request: object
    ) -> dict:
        headers = {"Authorization": f"Bearer {self.token}", "Version": version}
        try:
            for attempt in range(ATTEMPTS):
                response = await self.http.request(
                    method, BASE_URL + path, headers=headers, **request
                )
                # Only "too many requests" is retried: GHL did not run those.
                if response.status_code != 429 or attempt == ATTEMPTS - 1:
                    break
                await self.sleep(2**attempt)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as error:
            refused = getattr(error, "response", None)
            status = getattr(refused, "status_code", type(error).__name__)
            message = f"GHL {method} {path}: {status}"
            raise GhlError(message, existing_conversation(refused)) from None

    async def all_contacts(self) -> list[dict]:
        """Marked deprecated, but the search that replaces it has no documented body."""
        found: list[dict] = []
        cursor: dict = {}
        while True:
            params = {"locationId": self.location_id, "limit": PAGE, **cursor}
            body = await self.call("GET", "/contacts/", params=params)
            page, meta = body["contacts"], body.get("meta") or {}
            found += page
            if not page or not meta.get("startAfterId"):
                if len(page) == PAGE:
                    raise GhlError("GHL sent a full page of contacts and no way to the next")
                return found
            cursor = {key: meta[key] for key in ("startAfterId", "startAfter")}

    async def delete_contact(self, contact_id: str) -> None:
        await self.call("DELETE", f"/contacts/{contact_id}")

    async def create_contact(self, fields: dict) -> str:
        body = {"locationId": self.location_id, **fields}
        return (await self.call("POST", "/contacts/", json=body))["contact"]["id"]

    async def add_tags(self, contact_id: str, tags: list[str]) -> None:
        await self.call("POST", f"/contacts/{contact_id}/tags", json={"tags": tags})

    async def remove_tags(self, contact_id: str, tags: list[str]) -> None:
        await self.call("DELETE", f"/contacts/{contact_id}/tags", json={"tags": tags})

    async def contact(self, contact_id: str) -> dict:
        return (await self.call("GET", f"/contacts/{contact_id}"))["contact"]

    async def field_ids(self) -> dict[str, str]:
        """The location's contact custom fields: key -> id."""
        body = await self.call("GET", f"/locations/{self.location_id}/customFields")
        return {f["fieldKey"].removeprefix("contact."): f["id"] for f in body["customFields"]}

    async def enroll(self, contact_id: str, workflow_id: str) -> None:
        await self.call("POST", f"/contacts/{contact_id}/workflow/{workflow_id}", json={})

    async def talk(self, method: str, path: str, **request: object) -> dict:
        return await self.call(method, path, CONVERSATIONS_VERSION, **request)

    async def create_conversation(self, contact_id: str) -> str:
        body = {"locationId": self.location_id, "contactId": contact_id}
        return (await self.talk("POST", "/conversations/", json=body))["conversation"]["id"]

    async def send_inbound(
        self,
        conversation_id: str,
        contact_id: str,
        kind: str,
        text: str,
        email: str | None = None,
    ) -> None:
        """A message from the lead. Live chat and email need no conversation provider, but
        GHL refuses an email without `emailTo`: the lead's own address."""
        message = {
            "type": kind,
            "conversationId": conversation_id,
            "contactId": contact_id,
            "message": text,
        }
        if kind == "Email":
            message |= {
                "html": f"<p>{html.escape(text)}</p>",
                "subject": "Re: your request",
                "emailTo": email,
            }
        await self.talk("POST", "/conversations/messages/inbound", json=message)

    async def conversation(self, contact_id: str) -> str:
        """The contact's conversation, created if there is none: GHL refuses a second."""
        params = {"locationId": self.location_id, "contactId": contact_id}
        found = await self.talk("GET", "/conversations/search", params=params)
        if existing := found["conversations"]:
            return existing[0]["id"]
        try:
            return await self.create_conversation(contact_id)
        except GhlError as error:
            if error.conversation_id:  # the search lags behind a new conversation
                return error.conversation_id
            raise

    async def replies(self, conversation_id: str) -> list[dict[str, str]]:
        """What the lead was sent, newest first. Activity lines are not messages."""
        path = f"/conversations/{conversation_id}/messages"
        body = await self.talk("GET", path, params={"limit": PAGE})
        sent = []
        for message in body["messages"]["messages"]:
            kind = message.get("messageType", "")
            if message.get("direction") != "outbound" or kind.startswith("TYPE_ACTIVITY"):
                continue
            if kind == "TYPE_INTERNAL_COMMENT":
                continue
            text = message.get("body") or await self.email_text(message)
            sent.append({"id": message["id"], "text": plain(text)})
        return sent

    async def thread(self, conversation_id: str) -> list[dict[str, str]]:
        """Both sides of the conversation, newest first. Activity and staff notes are not
        messages."""
        path = f"/conversations/{conversation_id}/messages"
        body = await self.talk("GET", path, params={"limit": PAGE})
        said = [
            message
            for message in body["messages"]["messages"]
            if message.get("direction") in ("inbound", "outbound")
            and not message.get("messageType", "").startswith("TYPE_ACTIVITY")
            and message.get("messageType") != "TYPE_INTERNAL_COMMENT"
        ]
        return [
            {
                "id": message["id"],
                "direction": message["direction"],
                "text": plain(message.get("body") or await self.email_text(message)),
            }
            for message in said[:THREAD]
        ]

    async def send_email(self, contact_id: str, text: str) -> str:
        """Emails the contact, in their conversation. Returns the message id.

        POST /conversations/messages (apps/conversations.json): type, subType, contactId and
        status are required; the answer holds messageId."""
        message = {
            "type": "Email",
            "subType": "Email",
            "status": "pending",
            "contactId": contact_id,
            "subject": "Re: your request",
            "html": "<p>" + html.escape(text).replace("\n", "<br>") + "</p>",
        }
        return (await self.talk("POST", "/conversations/messages", json=message))["messageId"]

    async def email_text(self, message: dict) -> str:
        """The list leaves an email's text out; each of its ids holds a part."""
        ids = ((message.get("meta") or {}).get("email") or {}).get("messageIds") or []
        parts = [await self.talk("GET", f"/conversations/messages/email/{i}") for i in ids]
        return " ".join(part.get("emailMessage", part).get("body", "") for part in parts)

    async def state(
        self, contact_id: str, pipeline: str | None = None
    ) -> tuple[str | None, set[str], bool]:
        """The lead's stage (in the named pipeline, else the first found), tags and whether
        DND is on."""
        contact = await self.contact(contact_id)
        dnd = dnd_on(contact)
        params = {"location_id": self.location_id, "contact_id": contact_id}
        found = (await self.call("GET", "/opportunities/search", params=params))["opportunities"]
        stage = None
        if found:
            params = {"locationId": self.location_id}
            body = await self.call("GET", "/opportunities/pipelines", params=params)
            pipelines = [p for p in body["pipelines"] if pipeline in (None, p["name"])]
            names = {s["id"]: s["name"] for p in pipelines for s in p["stages"]}
            wanted = found if pipeline else found[:1]
            stages = (names.get(o["pipelineStageId"]) for o in wanted)
            stage = next((name for name in stages if name), None)
        return stage, set(contact.get("tags") or []), dnd
