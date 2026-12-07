"""get_quote and close_lost, and what they send to Jobber."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from test_booking import SETTINGS
from test_clients import FakeDirectory, existing
from test_reconfirm import QUOTE, FakeQuotes, queued

from booking_core.clients import Client
from booking_core.jobber import JobberUnavailable
from booking_core.quotes import JobberQuotes, Line, QuoteDesk
from booking_core.store import Store
from booking_core.tools import Tools

NODE = {
    "id": "quote-A",
    "quoteNumber": "17",
    "title": "AC replacement",
    "quoteStatus": "awaiting_response",
    "sentAt": "2026-09-01T16:00:00Z",
    "createdAt": "2026-09-01T16:00:00Z",
    "amounts": {"total": 8200.0},
    "client": {"id": "client-A"},
    "property": {"id": "home-A", "address": {"postalCode": "10001"}},
    "lineItems": {
        "nodes": [{"name": "Equipment", "description": "", "quantity": 1.0, "optional": False}],
        "pageInfo": {"hasNextPage": False},
    },
}


class NotedQuotes(FakeQuotes):
    def __init__(self) -> None:
        priced = replace(
            QUOTE,
            lines=(
                Line("Equipment ($6,450.00)", "Includes a $ 500 rebate", 1, False),
                Line("Surge protector", "", 2, True),
            ),
        )
        other = replace(
            QUOTE, quote=replace(QUOTE.quote, id="quote-B"), client_id="client-B"
        )
        super().__init__(priced, other)
        self.notes: list[tuple[str, str | None, str]] = []
        self.down = False

    async def add_note(self, client_id: str, quote_id: str | None, text: str) -> None:
        if self.down:
            raise JobberUnavailable("timed out")
        self.notes.append((client_id, quote_id, text))


class Office:
    def __init__(self, tmp_path: Path, queued_quote: str = "quote-A") -> None:
        self.quotes = NotedQuotes()
        self.store = Store(tmp_path / "app.db")
        self.store.save_campaign(queued("client-A", queued_quote))
        self.desk = QuoteDesk(self.quotes, self.store, SETTINGS)

    def get(self, quote_id: str | None = "quote-A", lead_id: str = "lead-A") -> dict:
        return asyncio.run(self.desk.get_quote(lead_id, quote_id))

    def lose(self, reason: str = "price", **target: str) -> dict:
        target = target or {"quote_id": "quote-A"}
        return asyncio.run(self.desk.close_lost("lead-A", reason, **target))

    def outcome(self) -> tuple[str | None, str | None]:
        row = self.store.campaign("client-A")[0]
        return row.outcome, row.lost_reason


@pytest.fixture
def office(tmp_path: Path) -> Office:
    return Office(tmp_path)


def test_a_quote_is_read_with_its_total_and_no_other_price(office: Office) -> None:
    reply = office.get()

    assert reply == {
        "ok": True,
        "quote_id": "quote-A",
        "quote_number": "17",
        "title": "AC replacement",
        "status": "awaiting_response",
        "open": True,
        "total": 8200.0,
        "sent_date": "2026-09-01",
        "line_items": [
            {
                "name": "Equipment ([amount])",
                "description": "Includes a [amount] rebate",
                "quantity": 1,
                "optional": False,
            },
            {"name": "Surge protector", "description": "", "quantity": 2, "optional": True},
        ],
        "more_line_items": False,
        "financing": SETTINGS.reactivation.financing_text,
        "client_id": "client-A",
        "property_id": "home-A",
        "zip": "10001",
    }


@pytest.mark.parametrize(
    ("quote_id", "lead_id"),
    [("quote-B", "lead-A"), ("nothing", "lead-A"), ("quote-A", "lead-Z"), ("quote-A", "")],
)
def test_a_quote_is_shown_only_to_its_own_lead(
    office: Office, quote_id: str, lead_id: str
) -> None:
    assert office.get(quote_id, lead_id) == {"ok": False, "error": "BAD_INPUT"}


def test_a_quote_holder_gets_their_quote_when_none_is_named(office: Office) -> None:
    assert office.get(None) == office.get("quote-A")


def test_two_queued_quotes_need_one_named(office: Office) -> None:
    office.store.save_campaign(queued("client-A", "quote-A2"))

    assert office.get(None) == {"ok": False, "error": "BAD_INPUT"}


@pytest.fixture
def past(tmp_path: Path) -> Office:
    """A past customer: queued with no quote."""
    return Office(tmp_path, queued_quote="")


def read_address(office: Office, *clients: Client, lead_id: str = "lead-A") -> dict:
    desk = QuoteDesk(office.quotes, office.store, SETTINGS, FakeDirectory(*clients))
    return asyncio.run(desk.get_quote(lead_id))


def test_a_past_customer_with_no_quote_gets_the_address_to_book_at(past: Office) -> None:
    reply = read_address(past, existing("client-A"))

    assert reply == {
        "ok": True,
        "client_id": "client-A",
        "property_id": "client-A-home",
        "zip": "10001",
    }


@pytest.mark.parametrize(
    ("client", "lead_id"),
    [
        (existing("client-A"), "lead-Z"),  # never queued
        (existing("client-B"), "lead-A"),  # the queued client is gone
        (replace(existing("client-A"), properties=()), "lead-A"),
        (replace(existing("client-A"), properties=existing().properties * 2), "lead-A"),
        (replace(existing("client-A"), archived=True), "lead-A"),
    ],
)
def test_no_address_is_guessed(past: Office, client: Client, lead_id: str) -> None:
    reply = read_address(past, client, lead_id=lead_id)

    assert reply == {"ok": False, "error": "BAD_INPUT"}


def test_closing_a_quote_as_lost_notes_it_once(office: Office) -> None:
    assert office.lose() == {"ok": True}
    assert office.lose("timing") == {"ok": True}

    assert office.quotes.notes == [("client-A", "quote-A", "Lost (AI): price")]
    assert office.outcome() == ("lost", "price")


def test_each_quote_is_closed_with_its_own_note_and_reason(office: Office) -> None:
    second = replace(QUOTE, quote=replace(QUOTE.quote, id="quote-A2"))
    office.quotes.quotes["quote-A2"] = second
    office.store.save_campaign(queued("client-A", "quote-A2"))

    office.lose("price")
    office.lose("competitor", quote_id="quote-A2")
    office.lose("other", client_id="client-A")  # nothing is left to close

    assert office.quotes.notes == [
        ("client-A", "quote-A", "Lost (AI): price"),
        ("client-A", "quote-A2", "Lost (AI): competitor"),
    ]
    reasons = {row.quote_id: row.lost_reason for row in office.store.campaign("client-A")}
    assert reasons == {"quote-A": "price", "quote-A2": "competitor"}


def test_a_quote_that_was_never_queued_cannot_be_closed(office: Office) -> None:
    office.quotes.quotes["quote-A2"] = replace(QUOTE, quote=replace(QUOTE.quote, id="quote-A2"))

    assert office.lose(quote_id="quote-A2")["error"] == "BAD_INPUT"
    assert office.quotes.notes == [] and office.outcome() == (None, None)


def test_a_past_customer_is_noted_on_the_client(office: Office) -> None:
    assert office.lose("already_done", client_id="client-A") == {"ok": True}

    assert office.quotes.notes == [("client-A", None, "Lost (AI): already_done")]
    assert office.outcome() == ("lost", "already_done")


@pytest.mark.parametrize(
    ("reason", "target"),
    [
        ("too far", {"quote_id": "quote-A"}),
        ("price", {"quote_id": "quote-B"}),
        ("price", {"client_id": "client-B"}),
        ("price", {"quote_id": "quote-A", "client_id": "client-B"}),
        ("price", {"quote_id": "", "client_id": ""}),
    ],
)
def test_close_lost_refuses_bad_input(office: Office, reason: str, target: dict) -> None:
    assert office.lose(reason, **target)["error"] == "BAD_INPUT"
    assert office.quotes.notes == [] and office.outcome() == (None, None)


def test_a_note_jobber_did_not_take_leaves_the_quote_open_to_a_retry(office: Office) -> None:
    office.quotes.down = True
    assert office.lose() == {"ok": False, "error": "UPSTREAM_DOWN"}
    assert office.outcome() == (None, None)

    office.quotes.down = False
    office.lose()

    assert office.outcome() == ("lost", "price")


def test_the_model_is_told_every_lost_reason() -> None:
    for reason in SETTINGS.reactivation.lost_reasons:
        assert reason in Tools.close_lost.__doc__


def test_a_quote_is_read_from_jobber(wire: Callable) -> None:
    jobber = wire({"quote": NODE})

    found = asyncio.run(JobberQuotes(jobber.client, SETTINGS).get("quote-A"))

    assert found == QUOTE
    assert jobber.sent[0]["variables"] == {"id": "quote-A"}


@pytest.mark.parametrize(
    "reply",
    [
        {"quote": None},
        {"errors": [{"message": "$id of type EncodedId! was provided invalid value"}]},
    ],
)
def test_an_unknown_quote_id_finds_nothing(wire: Callable, reply: dict) -> None:
    assert asyncio.run(JobberQuotes(wire(reply).client, SETTINGS).get("x")) is None


@pytest.mark.parametrize(
    ("quote_id", "mutation", "target"),
    [("quote-A", "quoteCreateNote", "quote-A"), (None, "clientCreateNote", "client-A")],
)
def test_a_note_goes_to_the_quote_or_the_client(
    wire: Callable, quote_id: str | None, mutation: str, target: str
) -> None:
    jobber = wire({mutation: {"userErrors": []}})

    asyncio.run(JobberQuotes(jobber.client, SETTINGS).add_note("client-A", quote_id, "Lost"))

    assert mutation in jobber.sent[0]["query"]
    assert jobber.sent[0]["variables"] == {"id": target, "input": {"message": "Lost"}}
