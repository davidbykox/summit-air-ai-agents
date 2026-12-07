"""Jobber's quotes: reading them, noting a lost one, and who may see which.

Fields from the API schema, version 2026-09-25: Quote, QuoteAmounts, QuoteFilterAttributes,
QuoteLineItem, QuoteLastTransitioned, ClientCreateNoteInput, QuoteCreateNoteInput."""

import asyncio
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from booking_core.clients import Directory
from booking_core.jobber import JobberClient, JobberError
from booking_core.results import Outcome, audited, fail, ok
from booking_core.settings import Settings
from booking_core.slots import BadSlot, check_lead
from booking_core.store import Store

AWAITING = "awaiting_response"
# Sent, and the customer has not decided.
OPEN = (AWAITING, "changes_requested")
# The customer said yes. A converted quote became a job.
APPROVED = ("approved", "converted")
# A dollar figure typed into a line's text, which no AI message may repeat.
MONEY = re.compile(r"\$\s*\d[\d,]*(?:\.\d+)?")
QUOTE_FIELDS = "id title quoteStatus sentAt createdAt amounts { total }"
SENT = """
query SentQuotes($filter: QuoteFilterAttributes, $after: String) {
  quotes(filter: $filter, first: 50, after: $after) {
    nodes { client { id } }
    pageInfo { endCursor hasNextPage }
  }
}"""
APPROVALS = """
query Approvals($filter: QuoteFilterAttributes, $after: String) {
  quotes(filter: $filter, first: 50, after: $after) {
    nodes { id client { id } amounts { total } lastTransitioned { approvedAt convertedAt } }
    pageInfo { endCursor hasNextPage }
  }
}"""
QUOTE = f"""
query Quote($id: EncodedId!) {{
  quote(id: $id) {{
    {QUOTE_FIELDS} quoteNumber
    client {{ id }}
    property {{ id address {{ postalCode }} }}
    lineItems(first: 50) {{
      nodes {{ name description quantity optional }}
      pageInfo {{ hasNextPage }}
    }}
  }}
}}"""
QUOTE_NOTE = """
mutation QuoteNote($id: EncodedId!, $input: QuoteCreateNoteInput!) {
  quoteCreateNote(quoteId: $id, input: $input) { userErrors { message path } }
}"""
CLIENT_NOTE = """
mutation ClientNote($id: EncodedId!, $input: ClientCreateNoteInput!) {
  clientCreateNote(clientId: $id, input: $input) { userErrors { message path } }
}"""


@dataclass(frozen=True)
class Quote:
    id: str
    status: str
    total: float
    sent: date | None  # local date; None if never sent
    created: date
    title: str = ""


@dataclass(frozen=True)
class Line:
    """One line of a quote. No price: only the quote's total may be quoted."""

    name: str
    description: str
    quantity: float
    optional: bool  # offered as an extra, so it may not be in the total


@dataclass(frozen=True)
class QuoteDetail:
    quote: Quote
    client_id: str
    property_id: str  # "" if the quote names none
    zip_code: str
    number: str
    title: str
    lines: tuple[Line, ...]
    more_lines: bool = False

    @property
    def is_open(self) -> bool:
        return self.quote.status in OPEN


@dataclass(frozen=True)
class Approval:
    quote_id: str
    client_id: str
    total: float
    at: datetime | None  # when it was approved, if Jobber says


def to_approval(node: dict) -> Approval:
    moved = node["lastTransitioned"]
    # The conversion's time only if no approval was recorded: it can come much later.
    at = moved["approvedAt"] or moved["convertedAt"]
    return Approval(
        node["id"],
        node["client"]["id"],
        node["amounts"]["total"],
        at and datetime.fromisoformat(at),
    )


def local_date(text: str, tz: ZoneInfo) -> date:
    return datetime.fromisoformat(text).astimezone(tz).date()


def to_quote(node: dict, tz: ZoneInfo) -> Quote:
    sent = node["sentAt"] and local_date(node["sentAt"], tz)
    return Quote(
        node["id"],
        node["quoteStatus"],
        node["amounts"]["total"],
        sent,
        local_date(node["createdAt"], tz),
        node.get("title") or "",
    )


def to_detail(node: dict, tz: ZoneInfo) -> QuoteDetail:
    home = node["property"] or {}
    lines = node["lineItems"]
    return QuoteDetail(
        to_quote(node, tz),
        node["client"]["id"],
        home.get("id", ""),
        (home.get("address") or {}).get("postalCode") or "",
        node["quoteNumber"],
        node["title"] or "",
        tuple(
            Line(line["name"], line["description"], line["quantity"], line["optional"])
            for line in lines["nodes"]
        ),
        lines["pageInfo"]["hasNextPage"],
    )


async def awaiting_clients(jobber: JobberClient, after: datetime, before: datetime) -> list[str]:
    """Who has a quote awaiting a response that was sent in the range. May repeat ids."""
    wanted = {
        "status": AWAITING,
        "sentAt": {"after": after.isoformat(), "before": before.isoformat()},
    }
    nodes = await jobber.every_node(SENT, {"filter": wanted}, ("quotes",))
    return [node["client"]["id"] for node in nodes if node["client"]]


class QuoteBook(Protocol):
    """Jobber's quotes. Failures raise jobber.JobberError."""

    async def get(self, quote_id: str) -> QuoteDetail | None: ...

    async def add_note(self, client_id: str, quote_id: str | None, text: str) -> None:
        """On the quote if one is given, else on the client. Changes neither."""
        ...


class ApprovalBook(Protocol):
    async def approvals(self, since: datetime) -> list[Approval]:
        """Every approved or converted quote that changed since then, and maybe a few older."""
        ...


class JobberQuotes:
    def __init__(self, jobber: JobberClient, settings: Settings) -> None:
        self.jobber = jobber
        self.settings = settings

    async def get(self, quote_id: str) -> QuoteDetail | None:
        try:
            node = (await self.jobber.gql(QUOTE, {"id": quote_id}))["quote"]
        except JobberError as error:
            # Only this one means "not shaped like a Jobber id".
            if "$id of type EncodedId! was provided invalid value" in str(error):
                return None
            raise
        if not node or not node["client"]:
            return None
        return to_detail(node, self.settings.tz)

    async def approvals(self, since: datetime) -> list[Approval]:
        # A day early, in case Jobber's clock and this one disagree.
        changed = {"after": (since - timedelta(days=1)).isoformat()}
        found = {}  # by quote id: one converted between the two reads is in both
        for status in APPROVED:
            wanted = {"status": status, "updatedAt": changed}
            nodes = await self.jobber.every_node(APPROVALS, {"filter": wanted}, ("quotes",))
            found |= {node["id"]: to_approval(node) for node in nodes if node["client"]}
        return list(found.values())

    async def add_note(self, client_id: str, quote_id: str | None, text: str) -> None:
        document = QUOTE_NOTE if quote_id else CLIENT_NOTE
        variables = {"id": quote_id or client_id, "input": {"message": text}}
        await self.jobber.gql(document, variables)


async def lead_quote(
    quotes: QuoteBook, store: Store, lead_id: str, quote_id: str
) -> QuoteDetail | None:
    """The quote, if it belongs to a Jobber client this lead was queued for."""
    clients = store.lead_clients(lead_id)
    if not clients:
        return None
    found = await quotes.get(quote_id)
    return found if found and found.client_id in clients else None


def shown(detail: QuoteDetail, settings: Settings) -> dict[str, object]:
    """What the agent may know of a quote."""
    quote = detail.quote
    return {
        "quote_id": quote.id,
        "quote_number": detail.number,
        "title": MONEY.sub("[amount]", detail.title),
        "status": quote.status,
        "open": detail.is_open,
        "total": quote.total,
        "sent_date": quote.sent and quote.sent.isoformat(),
        "line_items": [
            {
                "name": MONEY.sub("[amount]", line.name),
                "description": MONEY.sub("[amount]", line.description),
                "quantity": line.quantity,
                "optional": line.optional,
            }
            for line in detail.lines
        ],
        "more_line_items": detail.more_lines,
        "financing": settings.reactivation.financing_text,
        # What booking the reconfirm visit needs.
        "client_id": detail.client_id,
        "property_id": detail.property_id,
        "zip": detail.zip_code,
    }


class QuoteDesk:
    """The reactivation agent's two tools that do not book. One per server process."""

    def __init__(
        self,
        quotes: QuoteBook,
        store: Store,
        settings: Settings,
        directory: Directory | None = None,  # needed only for a lead with no quote
    ) -> None:
        self.quotes = quotes
        self.store = store
        self.settings = settings
        self.directory = directory
        self.lock = asyncio.Lock()  # so two calls cannot note one loss twice

    async def get_quote(self, lead_id: str, quote_id: str | None = None) -> dict[str, object]:
        work = self.read(lead_id, quote_id) if quote_id else self.unnamed(lead_id)
        return await audited(self.store, "get_quote", lead_id, {"quote_id": quote_id}, work)

    async def read(self, lead_id: str, quote_id: str) -> Outcome:
        try:
            check_lead(lead_id)
        except BadSlot as error:
            return fail("BAD_INPUT", str(error))
        found = await lead_quote(self.quotes, self.store, lead_id, quote_id)
        if found is None:
            return fail("BAD_INPUT", "the quote does not belong to this lead")
        decision = f"read quote #{found.number}: {found.quote.status}"
        return ok(decision, **shown(found, self.settings))

    async def unnamed(self, lead_id: str) -> Outcome:
        """The quote this lead was queued for, else a past customer's address."""
        queued = self.store.lead_quotes(lead_id)
        if len(queued) > 1:
            return fail("BAD_INPUT", f"the lead was queued for {len(queued)} quotes")
        if queued:
            return await self.read(lead_id, queued.pop())
        return await self.address(lead_id)

    async def address(self, lead_id: str) -> Outcome:
        """Where a past customer's visit goes. Nothing is picked if there is a choice."""
        try:
            check_lead(lead_id)
        except BadSlot as error:
            return fail("BAD_INPUT", str(error))
        clients = self.store.lead_clients(lead_id)
        if len(clients) != 1:
            return fail("BAD_INPUT", f"the lead was queued for {len(clients)} clients")
        client = await self.directory.get(next(iter(clients)))
        if client is None or client.archived or len(client.properties) != 1:
            return fail("BAD_INPUT", "no single address on file")
        home = client.properties[0]
        return ok(
            "read the customer's address",
            client_id=client.id,
            property_id=home.id,
            zip=home.zip_code,
        )

    async def close_lost(
        self,
        lead_id: str,
        reason: str,
        quote_id: str | None = None,
        client_id: str | None = None,
    ) -> dict[str, object]:
        args = {"reason": reason, "quote_id": quote_id, "client_id": client_id}
        work = self.close(lead_id, reason, quote_id, client_id)
        return await audited(self.store, "close_lost", lead_id, args, work)

    async def close(
        self, lead_id: str, reason: str, quote_id: str | None, client_id: str | None
    ) -> Outcome:
        try:
            check_lead(lead_id)
        except BadSlot as error:
            return fail("BAD_INPUT", str(error))
        reasons = self.settings.reactivation.lost_reasons
        if reason not in reasons:
            return fail("BAD_INPUT", "unknown lost reason", reasons=list(reasons))
        if not (quote_id or client_id):
            return fail("BAD_INPUT", "no quote or client to close")

        async with self.lock:
            if quote_id:
                found = await lead_quote(self.quotes, self.store, lead_id, quote_id)
                if found is None or (client_id and client_id != found.client_id):
                    return fail("BAD_INPUT", "the quote does not belong to this lead")
                client_id, quote_id = found.client_id, found.quote.id
            elif client_id not in self.store.lead_clients(lead_id):
                return fail("BAD_INPUT", "the client does not belong to this lead")
            rounds = [
                row
                for row in self.store.campaign(client_id)
                if row.ghl_contact_id == lead_id and (not quote_id or row.quote_id == quote_id)
            ]
            if not rounds:
                return fail("BAD_INPUT", "that quote is not in a campaign")
            if all(row.outcome for row in rounds):
                if any(row.outcome == "won" for row in rounds):
                    return fail("QUOTE_CLOSED", "the quote was already won")
                return ok("already closed as lost")
            # Jobber first: if the note fails, the next call tries again.
            await self.quotes.add_note(client_id, quote_id or None, f"Lost (AI): {reason}")
            self.store.close_lost(lead_id, client_id, quote_id or "", reason)
        return ok(f"closed as lost: {reason}")
