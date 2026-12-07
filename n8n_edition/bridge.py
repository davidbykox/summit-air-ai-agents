"""The two routes n8n calls: may the AI answer this, then send its answer.

n8n's webhook is public and passes on what it got, so the body is checked here and the
server picks which message is being answered. The gas/CO, stop and takeover rules run
again just before a message goes out."""

import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from booking_core.settings import Settings
from booking_core.store import Store
from n8n_edition.gate import Decision, decide, transcript
from scripts.ghl import Ghl, GhlError, plain

ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
CONTACT_FIELDS = {
    "id": "id",
    "first_name": "firstName",
    "last_name": "lastName",
    "phone": "phone",
    "email": "email",
    "address1": "address1",
    "postal_code": "postalCode",
}
# GHL custom fields the reactivation prompt reads.
CUSTOM_FIELDS = ("jobber_client_id", "jobber_quote_id", "last_service_date")
NO_REPLY = "NO_REPLY"  # the prompts' way to say: send nothing
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Body:
    contact_id: str
    message_id: str  # at /reply, the one /inbound gave
    text: str


def parse(raw: object) -> Body | None:
    if not isinstance(raw, dict):
        return None
    contact_id, message_id, text = (raw.get(k) for k in ("contact_id", "message_id", "text"))
    message_id, text = message_id or "", text or ""
    if not all(isinstance(value, str) for value in (contact_id, message_id, text)):
        return None
    if not ID.fullmatch(contact_id) or (message_id and not ID.fullmatch(message_id)):
        return None
    return Body(contact_id, message_id, text)


def form_message(contact: dict, field_id: str) -> dict[str, str] | None:
    """A web form puts the lead's words on the contact, not in the conversation."""
    values = {f["id"]: f.get("value") for f in contact.get("customFields") or []}
    if not (text := plain(str(values.get(field_id) or ""))):
        return None
    name = "form-" + hashlib.sha256(f"{contact['id']}:{text}".encode()).hexdigest()[:32]
    return {"id": name, "direction": "inbound", "text": text}


def moved_on(thread: list[dict], message_id: str) -> str | None:
    """Why the answer to `message_id` is now stale. `thread` is newest first."""
    ids = [m["id"] for m in thread]
    if message_id not in ids:
        return "superseded"
    newer = {m["direction"] for m in thread[: ids.index(message_id)]}
    if "outbound" in newer:
        return "answered"
    return "superseded" if newer else None


async def prompt_contact(ghl: Ghl, contact: dict) -> dict[str, str]:
    """The contact under the names the n8n prompts use."""
    shown = {name: contact.get(key) or "" for name, key in CONTACT_FIELDS.items()}
    values = {f["id"]: f.get("value") for f in contact.get("customFields") or []}
    ids = await ghl.field_ids() if values else {}
    return shown | {key: str(values.get(ids.get(key)) or "") for key in CUSTOM_FIELDS}


def routes(ghl: Ghl, store: Store, settings: Settings) -> list[Route]:
    async def check(contact_id: str, said: str) -> tuple[Decision, dict, list[dict], str]:
        """Decides on a fresh contact and conversation. `said` is customer text from n8n."""
        contact = await ghl.contact(contact_id)
        thread = await ghl.thread(await ghl.conversation(contact_id))
        if form := form_message(contact, settings.form_message_field):
            thread = [*thread, form]  # the oldest thing said
        newest = next((m for m in thread if m["direction"] == "inbound"), None)
        message_id = newest["id"] if newest else ""
        heard = chr(10).join((plain(said), newest["text"] if newest else ""))
        replied = bool(message_id) and store.replied(message_id)
        decision = decide(contact, heard, replied, settings.hazard_terms)
        if decision.reason == "hazard":
            # The tag starts GHL's emergency workflow: safety message and staff alert.
            await ghl.add_tags(contact_id, ["emergency"])
        elif decision.reply and not message_id:
            decision = Decision(False, "no-message")
        return decision, contact, thread, message_id

    def now() -> str:
        return datetime.now(UTC).isoformat()

    def run_key(contact_id: str, message_id: str) -> str:
        return f"run:{contact_id}:{message_id}"  # no message id holds a colon

    async def inbound(body: Body) -> JSONResponse:
        decision, contact, thread, message_id = await check(body.contact_id, body.text)
        # Claimed before the agent runs: two runs for one message could book twice.
        if decision.reply and not store.claim_reply(run_key(body.contact_id, message_id), now()):
            decision = Decision(False, "already-running")
        return JSONResponse(
            {
                "reply": decision.reply,
                "reason": decision.reason,
                "message_id": message_id,
                "contact": await prompt_contact(ghl, contact),
                "history": transcript(thread),
            }
        )

    async def reply(body: Body) -> JSONResponse:
        if not body.message_id or not body.text.strip():
            return JSONResponse({"error": "message_id and text are needed"}, status_code=400)
        decision, _, thread, _ = await check(body.contact_id, "")  # body.text is the AI's own
        if decision.reply:
            if not store.replied(run_key(body.contact_id, body.message_id)):
                decision = Decision(False, "unknown-message")
            elif store.replied(body.message_id):
                decision = Decision(False, "already-replied")
            elif stale := moved_on(thread, body.message_id):
                decision = Decision(False, stale)
        if decision.reply and not store.claim_reply(body.message_id, now()):
            decision = Decision(False, "already-replied")
        if decision.reply and NO_REPLY in body.text:
            decision = Decision(False, "no-reply")  # claimed: it was this message's answer
        if decision.reply:
            # Claimed first: a failed send leaves the message unanswered, never answered twice.
            await ghl.send_email(body.contact_id, body.text.strip())
        return JSONResponse({"sent": decision.reply, "reason": decision.reason})

    def endpoint(handle: Callable[[Body], Awaitable[JSONResponse]]):
        async def run(request: Request) -> JSONResponse:
            try:
                body = parse(await request.json())
            except (json.JSONDecodeError, UnicodeDecodeError):
                body = None
            if body is None:
                return JSONResponse({"error": "bad request"}, status_code=400)
            try:
                return await handle(body)
            except GhlError as error:
                log.warning("n8n: %s", error)
                return JSONResponse({"error": "GHL call failed"}, status_code=502)

        return run

    return [
        Route("/n8n/inbound", endpoint(inbound), methods=["POST"]),
        Route("/n8n/reply", endpoint(reply), methods=["POST"]),
    ]
