"""The campaign's side of GHL: contacts, tags and the Reactivation pipeline.

Nothing here sends a message. Paths and bodies: github.com/GoHighLevel/highlevel-api-docs,
apps/contacts.json, opportunities.json and locations.json."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from scripts.ghl import Ghl, GhlError

if TYPE_CHECKING:  # lists.py imports this module
    from reactivation.lists import Candidate

PIPELINE = "Reactivation"
QUEUED = "Queued"
WON = "Won"
TAG = "react"
WON_TAG = "quote-won"  # the email sequence stops on it
START_TAG = "react-start"  # adding it starts the email sequence
# A new round may take an opportunity back from these. The others are live, won or flagged.
RESTARTABLE = (QUEUED, "Contacted", "Later", "Lost", "No reply")
FIELDS = (
    "jobber_client_id",
    "jobber_quote_id",
    "quote_total",
    "quote_title",
    "last_service_date",
)
LABELS = {"stale_quote": "Stale quote", "past_customer": "Past customer"}
# A quote's title is typed freely and goes into an email nobody reads first.
PRICE_OR_OFFER = re.compile(
    r"[$€£%]|\d{3}|\d[.,]\d{3}|\d\s*k\b|\b(off|discount|save|savings|free|deal|sale|usd|dollars?)\b",
    re.IGNORECASE,
)
PLAIN_TITLE = "heating and cooling work"


@dataclass(frozen=True)
class Board:
    """The ids GHL gave to what `make lists` writes into."""

    pipeline_id: str
    queued_id: str
    won_id: str
    restartable: frozenset[str]  # stage ids
    fields: dict[str, str]  # field key -> id


def email_title(title: str) -> str:
    """The quote's title, unless it could state a price or an offer."""
    return PLAIN_TITLE if not title or PRICE_OR_OFFER.search(title) else title


async def board(ghl: Ghl) -> Board:
    """Fails, naming what is missing, before anything is written."""
    params = {"locationId": ghl.location_id}
    body = await ghl.call("GET", "/opportunities/pipelines", params=params)
    pipeline = next((p for p in body["pipelines"] if p["name"] == PIPELINE), None)
    if pipeline is None:
        raise GhlError(f"GHL has no pipeline named {PIPELINE}")
    stages = {stage["name"]: stage["id"] for stage in pipeline["stages"]}
    if absent := [name for name in (QUEUED, WON) if name not in stages]:
        raise GhlError(f"the {PIPELINE} pipeline has no stage named {', '.join(absent)}")
    body = await ghl.call("GET", f"/locations/{ghl.location_id}/customFields")
    ids = {f["fieldKey"].removeprefix("contact."): f["id"] for f in body["customFields"]}
    if missing := [key for key in FIELDS if key not in ids]:
        raise GhlError(f"GHL has no contact custom field {', '.join(missing)}")
    restartable = frozenset(stages[name] for name in RESTARTABLE if name in stages)
    fields = {key: ids[key] for key in FIELDS}
    return Board(pipeline["id"], stages[QUEUED], stages[WON], restartable, fields)


async def find_contact(ghl: Ghl, email: str) -> dict | None:
    params = {"locationId": ghl.location_id, "email": email}
    return (await ghl.call("GET", "/contacts/search/duplicate", params=params)).get("contact")


async def upsert_contact(ghl: Ghl, board: Board, listed: "Candidate", *, restart: bool) -> str:
    customer = listed.customer
    # A new round blanks what the last one wrote, so no old quote lingers.
    values: dict[str, object] = dict.fromkeys(FIELDS, "") if restart else {}
    values["jobber_client_id"] = customer.client_id
    if listed.quote:
        values |= {
            "jobber_quote_id": listed.quote.id,
            "quote_total": listed.quote.total,
            "quote_title": email_title(listed.quote.title),
        }
    else:
        values["last_service_date"] = listed.last_service.isoformat()
    # No phone: the campaign is email only, and GHL could merge two clients by a shared one.
    # No tags: an upsert would overwrite the ones the contact has.
    body = {
        "locationId": ghl.location_id,
        "firstName": customer.first_name,
        "lastName": customer.last_name,
        "email": customer.email,
        "customFields": [
            {"id": board.fields[key], "field_value": value} for key, value in values.items()
        ],
    }
    return (await ghl.call("POST", "/contacts/upsert", json=body))["contact"]["id"]


async def opportunity(ghl: Ghl, board: Board, contact_id: str) -> dict | None:
    params = {
        "location_id": ghl.location_id,
        "contact_id": contact_id,
        "pipeline_id": board.pipeline_id,
        "status": "all",
    }
    found = (await ghl.call("GET", "/opportunities/search", params=params))["opportunities"]
    return found[0] if found else None


async def queue(
    ghl: Ghl, board: Board, listed: "Candidate", existing: str | None, *, restart: bool
) -> str | None:
    """Puts the client in the pipeline as Queued and returns the contact id.

    None, with nothing written, means the contact's opportunity has moved on. A new round
    may take it back from a quiet stage."""
    found = await opportunity(ghl, board, existing) if existing else None
    allowed = board.restartable if restart else {board.queued_id}
    if found and found["pipelineStageId"] not in allowed:
        return None
    contact_id = await upsert_contact(ghl, board, listed, restart=restart)
    await ghl.add_tags(contact_id, [TAG])
    customer = listed.customer
    wanted = {
        "pipelineId": board.pipeline_id,
        "pipelineStageId": board.queued_id,
        "name": f"{customer.first_name} {customer.last_name} - {LABELS[listed.list]}",
        "status": "open",
        "monetaryValue": listed.value,
    }
    if not found:
        body = wanted | {"locationId": ghl.location_id, "contactId": contact_id}
        await ghl.call("POST", "/opportunities/", json=body)
    elif restart:
        await ghl.call("PUT", f"/opportunities/{found['id']}", json=wanted)
    return contact_id


async def mark_won(ghl: Ghl, board: Board, contact_id: str, value: float) -> None:
    """The tag first: it stops the emails even if the opportunity cannot be moved."""
    await ghl.add_tags(contact_id, [WON_TAG])
    found = await opportunity(ghl, board, contact_id)
    if found is None:
        raise GhlError(f"GHL has no {PIPELINE} opportunity for contact {contact_id}")
    # The dashboard totals won value by status, and the pipeline shows the stage: set both.
    body = {
        "pipelineId": board.pipeline_id,
        "pipelineStageId": board.won_id,
        "status": "won",
        "monetaryValue": value,
    }
    await ghl.call("PUT", f"/opportunities/{found['id']}", json=body)
