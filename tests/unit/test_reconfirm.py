"""A reconfirm visit: Demo 1's booking, plus the checks on the old quote."""

import asyncio
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from test_booking import ADVISOR, KEY, SETTINGS, Desk, at

from booking_core.booking import Bookings
from booking_core.quotes import Line, Quote, QuoteDetail
from booking_core.store import CampaignContact

QUOTE = QuoteDetail(
    Quote(
        "quote-A",
        "awaiting_response",
        8200.0,
        date(2026, 9, 1),
        date(2026, 9, 1),
        "AC replacement",
    ),
    client_id="client-A",
    property_id="home-A",
    zip_code="10001",
    number="17",
    title="AC replacement",
    lines=(Line("Equipment", "", 1, False),),
)


class FakeQuotes:
    """Jobber's quotes in memory."""

    def __init__(self, *quotes: QuoteDetail) -> None:
        self.quotes = {detail.quote.id: detail for detail in quotes}
        self.reads: list[str] = []

    async def get(self, quote_id: str) -> QuoteDetail | None:
        self.reads.append(quote_id)
        await asyncio.sleep(0)
        return self.quotes.get(quote_id)

    def set_status(self, quote_id: str, status: str) -> None:
        detail = self.quotes[quote_id]
        self.quotes[quote_id] = replace(detail, quote=replace(detail.quote, status=status))


def queued(client_id: str, quote_id: str, contact_id: str = "lead-A") -> CampaignContact:
    return CampaignContact(
        contact_id, client_id, quote_id, "stale_quote", 8200.0, "2026-11-29T09:00:00-05:00"
    )


class Quoted(Desk):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        other = replace(
            QUOTE, quote=replace(QUOTE.quote, id="quote-B"), client_id="client-B"
        )
        second = replace(QUOTE, quote=replace(QUOTE.quote, id="quote-A2"), number="18")
        self.quotes = FakeQuotes(QUOTE, other, second)
        self.store.save_campaign(queued("client-A", "quote-A"))
        self.bookings = Bookings(
            self.schedule, self.store, SETTINGS, KEY, lambda: self.now, quotes=self.quotes
        )

    def slot(self, hour: int = 10) -> str:
        return self.token(at(2, hour), ADVISOR, "reconfirm")

    def ask(self, slot_id: str, **changes: str) -> dict:
        return self.request(quote_id="quote-A") | {"slot_id": slot_id} | changes

    def reconfirm(self, slot_id: str, **changes: str) -> dict:
        return asyncio.run(self.bookings.book_reconfirm_visit(**self.ask(slot_id, **changes)))


@pytest.fixture
def quoted(tmp_path: Path) -> Quoted:
    return Quoted(tmp_path)


def test_a_reconfirm_visit_is_an_advisor_assessment_linked_to_its_quote(
    quoted: Quoted,
) -> None:
    offered = quoted.times("reconfirm")["slots"]

    reply = quoted.reconfirm(offered[0]["slot_id"])

    assert reply["ok"] is True
    assert (reply["request_id"], reply["assessment_id"]) == ("parent-1", "item-1")
    kind, request, visit = quoted.schedule.created[0]
    assert (kind, visit.staff_id) == ("assessment", ADVISOR)
    assert "quote #17" in request.notes
    assert "8200" not in request.notes
    booking = quoted.store.booking_by_item("item-1")
    assert (booking.source, booking.quote_id) == ("reactivation", "quote-A")


@pytest.mark.parametrize("second_hour", [10, 14])
def test_a_second_call_for_a_quote_returns_the_same_booking(
    quoted: Quoted, second_hour: int
) -> None:
    first = quoted.reconfirm(quoted.slot())

    assert quoted.reconfirm(quoted.slot(second_hour)) == first
    quoted.quotes.set_status("quote-A", "approved")  # it is still booked
    assert quoted.reconfirm(quoted.slot(second_hour)) == first
    assert len(quoted.schedule.created) == 1


def test_another_spelling_of_a_quote_id_is_the_same_quote(quoted: Quoted) -> None:
    quoted.quotes.quotes["other-spelling"] = QUOTE  # Jobber answers to both
    first = quoted.reconfirm(quoted.slot(), quote_id="other-spelling")

    assert quoted.reconfirm(quoted.slot(14)) == first
    assert quoted.store.booking_by_item("item-1").quote_id == "quote-A"
    assert len(quoted.schedule.created) == 1


def test_two_calls_at_once_for_a_quote_book_one_visit(quoted: Quoted) -> None:
    calls = [quoted.ask(quoted.slot(10)), quoted.ask(quoted.slot(14))]

    async def both() -> list[dict]:
        return await asyncio.gather(
            *(quoted.bookings.book_reconfirm_visit(**call) for call in calls)
        )

    first, second = asyncio.run(both())

    assert first == second
    assert len(quoted.schedule.created) == 1


@pytest.mark.parametrize("status", ["approved", "converted", "archived", "draft"])
def test_a_quote_that_is_no_longer_open_cannot_be_booked(
    quoted: Quoted, status: str
) -> None:
    slot_id = quoted.slot()
    quoted.quotes.set_status("quote-A", status)

    assert quoted.reconfirm(slot_id) == {"ok": False, "error": "QUOTE_CLOSED"}
    assert quoted.schedule.created == []


def test_a_quote_with_requested_changes_is_still_open(quoted: Quoted) -> None:
    quoted.quotes.set_status("quote-A", "changes_requested")

    assert quoted.reconfirm(quoted.slot())["ok"] is True


@pytest.mark.parametrize(
    "changes",
    [
        {"quote_id": "quote-B"},  # another client's quote
        {"quote_id": "nothing"},
        {"quote_id": ""},
        {"client_id": "client-B", "property_id": "home-B"},
    ],
)
def test_only_the_leads_own_quote_can_be_booked(
    quoted: Quoted, changes: dict
) -> None:
    assert quoted.reconfirm(quoted.slot(), **changes) == {"ok": False, "error": "BAD_INPUT"}
    assert quoted.schedule.created == []


def test_a_lead_outside_the_campaign_has_no_quote(quoted: Quoted) -> None:
    slot_id = quoted.token(at(2, 10), ADVISOR, "reconfirm", lead="lead-Z")

    reply = quoted.reconfirm(slot_id, lead_id="lead-Z", client_id="client-A", property_id="home-A")

    assert reply["error"] == "BAD_INPUT"
    assert quoted.quotes.reads == []


def test_gas_wording_stops_a_reconfirm_before_anything_is_read(
    quoted: Quoted,
) -> None:
    reply = quoted.reconfirm(quoted.slot(), issue_summary="Yes, but I smell gas")

    assert reply["error"] == "SAFETY_BLOCK"
    assert quoted.quotes.reads == [] and quoted.schedule.created == []


@pytest.mark.parametrize("visit_type", ["estimate", "repair"])
def test_the_reconfirm_tool_books_only_reconfirm_slots(
    quoted: Quoted, visit_type: str
) -> None:
    staff = ADVISOR if visit_type == "estimate" else SETTINGS.staff.techs[0]
    slot_id = quoted.token(at(2, 10), staff, visit_type)

    assert quoted.reconfirm(slot_id)["error"] == "BAD_INPUT"
    assert quoted.schedule.created == []


def test_another_quotes_lost_visit_is_recorded_for_it_and_not_handed_to_this_one(
    quoted: Quoted,
) -> None:
    quoted.store.save_campaign(queued("client-A", "quote-A2"))
    quoted.schedule.lose_reply = True
    quoted.reconfirm(quoted.slot())

    reply = quoted.reconfirm(quoted.slot(14), quote_id="quote-A2")

    assert reply["assessment_id"] == "item-2"
    assert quoted.store.booking_by_item("item-1").quote_id == "quote-A"
    assert quoted.store.booking_by_item("item-2").quote_id == "quote-A2"


@pytest.mark.parametrize(
    ("status", "error"), [("approved", "QUOTE_CLOSED"), ("awaiting_response", "SLOT_TAKEN")]
)
@pytest.mark.parametrize("recorded", [True, False], ids=["same slot token", "record lost"])
def test_one_quotes_visit_never_answers_for_another(
    quoted: Quoted, status: str, error: str, recorded: bool
) -> None:
    quoted.store.save_campaign(queued("client-A", "quote-A2"))
    slot_id = quoted.slot()
    quoted.reconfirm(slot_id)
    quoted.quotes.set_status("quote-A2", status)
    if not recorded:  # another token for the same time
        slot_id = quoted.token(at(2, 10), ADVISOR, "reconfirm")

    assert quoted.reconfirm(slot_id, quote_id="quote-A2")["error"] == error
    assert len(quoted.schedule.created) == 1


@pytest.mark.parametrize(("lead", "source"), [("lead-A", "reactivation"), ("lead-B", "lead")])
def test_a_booking_records_which_demo_it_came_from(
    quoted: Quoted, lead: str, source: str
) -> None:
    quoted.book(quoted.token(lead=lead), lead_id=lead)

    booking = quoted.store.booking_by_item("item-1")
    assert (booking.source, booking.quote_id) == (source, "")
