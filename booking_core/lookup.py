"""Which visits a customer has, found by their phone or email rather than the chat's lead id."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from booking_core.clients import EMAIL, Clients, to_e164
from booking_core.results import Outcome, audited, fail, ok
from booking_core.slots import label
from booking_core.store import Store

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
        items = await self.calendar.upcoming(homes, now, now + HORIZON) if homes else []
        # Only the time and kind: never a name or an address.
        visits = [
            {"label": label(item.start.astimezone(now.tzinfo)), "type": item.kind}
            for item in sorted(items, key=lambda item: item.start)
            if item.start > now
        ]
        return ok(f"{len(visits)} upcoming visits", visits=visits)
