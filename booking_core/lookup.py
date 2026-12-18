"""Which visits a customer has, found by their phone or email rather than the chat's lead id."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from booking_core.clients import EMAIL, Client, Clients, to_e164
from booking_core.results import Outcome, audited, fail, ok
from booking_core.slots import label
from booking_core.store import Booking, Store

HORIZON = timedelta(days=60)


@dataclass(frozen=True)
class Upcoming:
    start: datetime
    kind: str  # "visit" or "estimate"


class Calendar(Protocol):
    """Jobber's calendar. Failures raise jobber.JobberError."""

    async def upcoming(
        self, property_ids: Sequence[str], start: datetime, end: datetime
    ) -> Sequence[Upcoming]:
        """Every visit and assessment at those properties that starts in the range."""
        ...


# Jobber's name for what a booking's kind is, as the calendar reports it.
KIND_OF = {"job": "visit", "assessment": "estimate"}


def shown(item: Upcoming, now: datetime) -> dict[str, str]:
    """Only the time and kind: never a name or an address."""
    return {"label": label(item.start.astimezone(now.tzinfo)), "type": item.kind}


async def upcoming_visits(calendar: Calendar, homes: Sequence[str], now: datetime) -> list[Upcoming]:
    """The visits at these properties still to come within HORIZON, soonest first."""
    items = await calendar.upcoming(homes, now, now + HORIZON) if homes else []
    return sorted((item for item in items if item.start > now), key=lambda item: item.start)


def problem_of(item: Upcoming, rows: Sequence[Booking]) -> str:
    """The stored issue of the booking made here for this visit, '' if there is none."""
    row = next((r for r in rows if same_visit(item, r)), None)
    return row.summary if row else ""


def same_visit(item: Upcoming, row: Booking) -> bool:
    return item.kind == KIND_OF[row.kind] and item.start == datetime.fromisoformat(row.start_at)


class VisitLookup:
    def __init__(
        self, clients: Clients, calendar: Calendar, store: Store, clock: Callable[[], datetime]
    ) -> None:
        self.clients = clients
        self.calendar = calendar
        self.store = store
        self.clock = clock

    async def my_visits(
        self, lead_id: str, phone: str, email: str | None = None
    ) -> dict[str, object]:
        # Not the values themselves: they are the customer's.
        args = {"phone": bool(phone), "email": bool(email)}
        return await audited(self.store, "my_visits", lead_id, args, self.find(phone, email))

    async def find(self, phone: str, email: str | None) -> Outcome:
        number = to_e164(phone)
        address = (email or "").strip().lower() or None
        if not number or (address and not EMAIL.fullmatch(address)):
            return fail("BAD_INPUT", "unreadable phone or email")
        found, _ = await self.clients.matches(number, address)
        homes = [home.id for client in found if not client.archived for home in client.properties]
        now = self.clock()
        visits = [shown(item, now) for item in await upcoming_visits(self.calendar, homes, now)]
        return ok(f"{len(visits)} upcoming visits", visits=visits)

    async def who_am_i(self, lead_id: str) -> dict[str, object]:
        # No arguments: the caller is known from caller ID, never asked.
        return await audited(self.store, "who_am_i", lead_id, {}, self.identify(lead_id))

    async def identify(self, lead_id: str) -> Outcome:
        """The caller's first name and visits. The store keeps only a hash of their number, so
        they are found through the bookings made from it, not by a phone search."""
        caller = self.store.caller_of(lead_id)
        if not caller:
            return fail("NO_CALLER_ID", "hidden number, or not a call from a phone")
        rows = self.store.bookings_of_caller(caller)
        client = await self.newest_client(rows)
        if client is None:
            return ok("unknown caller", known=False)
        mine = [row for row in rows if row.jobber_client_id == client.id]
        # A cancelled visit may still be on Jobber's calendar until it is cleared.
        gone = [row for row in mine if row.cancelled]
        live = [row for row in mine if not row.cancelled]
        now = self.clock()
        homes = [home.id for home in client.properties]
        visits = []
        for item in await upcoming_visits(self.calendar, homes, now):
            if any(same_visit(item, row) for row in gone):
                continue
            visit = shown(item, now)
            if problem := problem_of(item, live):  # only for a visit this number booked here
                visit["problem"] = problem
            visits.append(visit)
        return ok(
            f"known caller, {len(visits)} upcoming visits",
            known=True,
            first_name=client.first_name,
            visits=visits,
        )

    async def newest_client(self, rows: Sequence[Booking]) -> Client | None:
        """The active Jobber client of the caller's latest booking, or of an earlier one."""
        for client_id in dict.fromkeys(row.jobber_client_id for row in rows):
            client = await self.clients.directory.get(client_id)
            if client and not client.archived:
                return client
        return None
