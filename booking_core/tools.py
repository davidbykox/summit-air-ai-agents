"""The tools the agents may call. The docstrings are what the model reads.

Each GHL agent gets only its own through the connector's allowlist."""

import json
from collections.abc import Callable
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent
from pydantic import ValidationError

from booking_core.area import in_area, normalize_zip
from booking_core.booking import Bookings
from booking_core.clients import Clients
from booking_core.lookup import VisitLookup
from booking_core.quotes import QuoteDesk
from booking_core.results import Outcome, audited, fail, ok
from booking_core.settings import Settings, VisitType
from booking_core.store import Store

# The phone line's tools: no email, no quotes, no past-visit lookups.
VOICE_TOOLS = frozenset(
    {
        "check_service_area",
        "find_or_create_caller",
        "find_open_times",
        "book_visit",
        "book_estimate",
        "reschedule_visit",
        "who_am_i",
        "cancel_visit",
    }
)


class Tools:
    def __init__(
        self,
        clients: Clients,
        bookings: Bookings,
        quotes: QuoteDesk,
        store: Store,
        settings: Settings,
    ) -> None:
        self.clients = clients
        self.bookings = bookings
        self.quotes = quotes
        self.store = store
        self.settings = settings
        self.lookup = VisitLookup(clients, bookings.schedule, store, bookings.clock)

    def all(self) -> tuple[Callable, ...]:
        return (
            self.check_service_area,
            self.find_or_create_client,
            self.find_open_times,
            self.book_visit,
            self.book_estimate,
            self.get_quote,
            self.my_visits,
            self.book_reconfirm_visit,
            self.close_lost,
        )

    def voice(self) -> tuple[Callable, ...]:
        return (
            self.check_service_area,
            self.find_or_create_caller,
            self.find_open_times,
            self.book_visit,
            self.book_estimate,
            self.reschedule_visit,
            self.who_am_i,
            self.cancel_visit,
        )

    async def reject(self, tool: str, lead_id: str, fields: list[str]) -> dict[str, object]:
        """The audit row and reply for a call whose arguments never reached a tool."""

        async def refuse() -> Outcome:
            names = ", ".join(fields)
            return fail("BAD_INPUT", f"rejected arguments: {names}", fields=fields)

        # No argument values: nothing has checked what they hold.
        return await audited(self.store, tool, lead_id, {}, refuse())

    async def check_service_area(self, lead_id: str, zip: str) -> dict[str, object]:
        """Call before offering any time. Returns in_area true or false."""
        work = self.look_up(zip)
        return await audited(self.store, "check_service_area", lead_id, {"zip": zip}, work)

    async def look_up(self, zip_text: str) -> Outcome:
        if not (zip_code := normalize_zip(zip_text)):
            return fail("BAD_INPUT", "unreadable ZIP")
        served = in_area(zip_code, self.settings)
        state = "served" if served else "not served"
        return ok(f"ZIP {zip_code} is {state}", in_area=served)

    async def find_or_create_client(
        self,
        lead_id: str,
        first_name: str,
        last_name: str,
        phone: str,
        street: str,
        zip: str,
        email: str | None = None,
    ) -> dict[str, object]:
        """Call once you have the name, phone and address, before booking. Returns client_id
        and property_id. Never creates duplicates. Leave email out if there is none."""
        return await self.clients.find_or_create(
            lead_id, first_name, last_name, phone, email, street, zip
        )

    async def find_or_create_caller(
        self, lead_id: str, first_name: str, last_name: str, phone: str, street: str, zip: str
    ) -> dict[str, object]:
        """Call once you have the caller's name, phone and address, before booking. Returns
        client_id and property_id. Never creates duplicates."""
        return await self.clients.find_or_create(
            lead_id, first_name, last_name, phone, None, street, zip
        )

    async def find_open_times(
        self, lead_id: str, visit_type: VisitType, zip: str, preferred_start: str | None = None
    ) -> dict[str, object]:
        """Free times for a visit. Offer only the times this returns, using each label word
        for word. Use emergency for no heat or AC out, estimate for a new system, reconfirm
        to go over a quote already sent. preferred_start is the time the customer asked for, as YYYY-MM-DDTHH:MM."""
        return await self.bookings.find_open_times(lead_id, visit_type, zip, preferred_start)

    async def book_visit(
        self, lead_id: str, client_id: str, property_id: str, slot_id: str, issue_summary: str
    ) -> dict[str, object]:
        """Book a repair, tune-up or emergency visit the customer picked. slot_id comes from
        find_open_times, copied exactly. Say it is booked only when ok is true. On SLOT_TAKEN
        offer the returned alternatives. Never call for gas smell or carbon monoxide."""
        return await self.bookings.book_visit(
            lead_id, client_id, property_id, slot_id, issue_summary
        )

    async def book_estimate(
        self, lead_id: str, client_id: str, property_id: str, slot_id: str, issue_summary: str
    ) -> dict[str, object]:
        """Book an estimate for a new or replacement system. slot_id comes from
        find_open_times with visit_type estimate, copied exactly. Say it is booked only when
        ok is true. On SLOT_TAKEN offer the returned alternatives. Never call for gas smell
        or carbon monoxide."""
        return await self.bookings.book_estimate(
            lead_id, client_id, property_id, slot_id, issue_summary
        )

    async def reschedule_visit(self, lead_id: str, slot_id: str) -> dict[str, object]:
        """Move the caller's booked visit to a time they picked: one booked in this call, or in
        an earlier call from the same phone number. slot_id comes from find_open_times with the
        same visit_type, copied exactly. Say it is moved only when ok is true, from was to the
        label returned. On SLOT_TAKEN offer the returned alternatives. On CANNOT_MOVE say you
        cannot change it by phone. Never call for gas smell or carbon monoxide."""
        return await self.bookings.reschedule_visit(lead_id, slot_id)

    async def cancel_visit(self, lead_id: str, visit_type: VisitType) -> dict[str, object]:
        """Cancel the caller's next booked visit of that type, one booked in this call or in an
        earlier call from the same phone number. Call only after reading the visit back and the
        caller saying yes. Say it is cancelled only when ok is true, using the label returned.
        On CANNOT_CANCEL say you cannot change it by phone. Never call for gas smell or carbon
        monoxide."""
        return await self.bookings.cancel_visit(lead_id, visit_type)

    async def who_am_i(self, lead_id: str) -> dict[str, object]:
        """Call when the caller asks who they are, whether they are booked, or when their visit
        is. Takes no phone number: the caller is known from caller ID. Returns known, their first
        name and their upcoming visits, each with a label, a type and, if you booked it, the
        problem. Say only what this returns: never guess. On NO_CALLER_ID or known false say you
        cannot tell who is calling."""
        return await self.lookup.who_am_i(lead_id)

    async def get_quote(self, lead_id: str, quote_id: str | None = None) -> dict[str, object]:
        """Read the customer's quote before talking about it. Returns its line items, total,
        status and financing wording, plus the client_id, property_id and zip to book with.
        total is the only price of the quote you may state, exactly as given. Never discount,
        match or re-quote. With no quote ID, leave quote_id out: returns the quote this customer
        was asked about, with its quote_id, or for a past customer only the client_id,
        property_id and zip to book with."""
        return await self.quotes.get_quote(lead_id, quote_id)

    async def my_visits(
        self, lead_id: str, phone: str, email: str | None = None
    ) -> dict[str, object]:
        """Call when the customer asks whether they are booked, or when their visit is. Needs
        the phone number they gave; add their email if you have one. Returns their upcoming
        visits, each with a label and a type (visit or estimate); an empty list means none.
        Say only what this returns: never guess a time."""
        return await self.lookup.my_visits(lead_id, phone, email)

    async def book_reconfirm_visit(
        self,
        lead_id: str,
        client_id: str,
        property_id: str,
        slot_id: str,
        quote_id: str,
        issue_summary: str,
    ) -> dict[str, object]:
        """Book the advisor visit that reconfirms an open quote. slot_id comes from
        find_open_times with visit_type reconfirm, copied exactly. Say it is booked only when
        ok is true, at the label returned: a quote that already has its visit returns that one.
        On SLOT_TAKEN offer the returned alternatives. On QUOTE_CLOSED thank the customer and
        book nothing. Never call for gas smell or carbon monoxide."""
        return await self.bookings.book_reconfirm_visit(
            lead_id, client_id, property_id, slot_id, quote_id, issue_summary
        )

    async def close_lost(
        self,
        lead_id: str,
        reason: str,
        quote_id: str | None = None,
        client_id: str | None = None,
    ) -> dict[str, object]:
        """Record that the customer said no. reason is one of price, timing, competitor,
        already_done or other. Give quote_id for a quote, or client_id for a past customer.
        Changes nothing on the quote."""
        return await self.quotes.close_lost(lead_id, reason, quote_id, client_id)


class BookingServer(MCPServer):
    """The SDK checks arguments before a tool runs. This audits and answers those
    refusals too, without the SDK's message, which repeats the values sent."""

    def __init__(
        self, tools: Tools, extra: tuple[Callable, ...] = (), voice: bool = False
    ) -> None:
        super().__init__("summit-booking")
        self.tools = tools
        for tool in (*(tools.voice() if voice else tools.all()), *extra):
            self.add_tool(tool)

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as error:
            if not isinstance(cause := error.__cause__, ValidationError):
                raise
            fields = sorted({str(problem["loc"][0]) for problem in cause.errors()})
            lead_id = arguments.get("lead_id")
            reply = await self.tools.reject(
                name, lead_id if isinstance(lead_id, str) else "", fields
            )
            text = TextContent(type="text", text=json.dumps(reply))
            return CallToolResult(content=[text], is_error=True)
