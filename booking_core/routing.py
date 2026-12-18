"""One phone line tool set for many clients: each call is answered with its own client's facts.

The inbound webhook records which client's number a call rang. Every tool call carries the
call id as lead_id, so each one is handed to that client's tools. A call the server never saw
ring (a retried webhook, a body it could not read) is Summit Air's."""

from collections.abc import Callable

from booking_core.roster import DEFAULT_SLUG
from booking_core.settings import VisitType
from booking_core.store import Store
from booking_core.tools import Tools


class RoutedTools:
    def __init__(self, by_slug: dict[str, Tools], store: Store) -> None:
        self.by_slug = by_slug
        self.store = store

    def pick(self, lead_id: str) -> Tools:
        slug = self.store.client_of(lead_id) if lead_id else ""
        return self.by_slug.get(slug) or self.by_slug[DEFAULT_SLUG]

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
        return await self.pick(lead_id).reject(tool, lead_id, fields)

    async def check_service_area(self, lead_id: str, zip: str) -> dict[str, object]:
        return await self.pick(lead_id).check_service_area(lead_id, zip)

    async def find_or_create_caller(
        self, lead_id: str, first_name: str, last_name: str, phone: str, street: str, zip: str
    ) -> dict[str, object]:
        tools = self.pick(lead_id)
        return await tools.find_or_create_caller(lead_id, first_name, last_name, phone, street, zip)

    async def find_open_times(
        self, lead_id: str, visit_type: VisitType, zip: str, preferred_start: str | None = None
    ) -> dict[str, object]:
        tools = self.pick(lead_id)
        return await tools.find_open_times(lead_id, visit_type, zip, preferred_start)

    async def book_visit(
        self, lead_id: str, client_id: str, property_id: str, slot_id: str, issue_summary: str
    ) -> dict[str, object]:
        tools = self.pick(lead_id)
        return await tools.book_visit(lead_id, client_id, property_id, slot_id, issue_summary)

    async def book_estimate(
        self, lead_id: str, client_id: str, property_id: str, slot_id: str, issue_summary: str
    ) -> dict[str, object]:
        tools = self.pick(lead_id)
        return await tools.book_estimate(lead_id, client_id, property_id, slot_id, issue_summary)

    async def reschedule_visit(self, lead_id: str, slot_id: str) -> dict[str, object]:
        return await self.pick(lead_id).reschedule_visit(lead_id, slot_id)

    async def cancel_visit(self, lead_id: str, visit_type: VisitType) -> dict[str, object]:
        return await self.pick(lead_id).cancel_visit(lead_id, visit_type)

    async def who_am_i(self, lead_id: str) -> dict[str, object]:
        return await self.pick(lead_id).who_am_i(lead_id)


# The model reads these, so they are the same words the single-client tools carry.
for _name in (
    "check_service_area",
    "find_or_create_caller",
    "find_open_times",
    "book_visit",
    "book_estimate",
    "reschedule_visit",
    "cancel_visit",
    "who_am_i",
):
    getattr(RoutedTools, _name).__doc__ = getattr(Tools, _name).__doc__
