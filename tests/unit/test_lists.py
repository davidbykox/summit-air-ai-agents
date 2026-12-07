"""Who goes on which list, and who a skip rule keeps off it."""

from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest
from test_booking import SETTINGS

from booking_core.quotes import Quote
from reactivation.lists import (
    PAST,
    STALE,
    Customer,
    candidate,
    skip_reason,
    to_customer,
)

TODAY = date(2026, 11, 29)
NOW = datetime(2026, 11, 29, 12, tzinfo=SETTINGS.tz)


def ago(days: int) -> date:
    return TODAY - timedelta(days=days)


def quote(days: int, total: float = 6000, status: str = "awaiting_response") -> Quote:
    # Created today, like the seeded ones: only the sent date says how old a quote is.
    return Quote(f"quote-{days}-{total}", status, total, ago(days), TODAY)


def customer(**changes: object) -> Customer:
    plain = Customer("client-1", "Alex", "Archer", "me+q01@example.com")
    return replace(plain, **changes)


def reason(
    who: Customer, *, dnd: bool = False, campaign: date | None = None
) -> str | None:
    found = candidate(who, SETTINGS, TODAY)
    assert found is not None
    return skip_reason(found, SETTINGS, TODAY, ghl_dnd=dnd, last_campaign=campaign)


@pytest.mark.parametrize(("days", "listed"), [(29, False), (30, True), (180, True), (181, False)])
def test_a_quote_is_stale_from_30_to_180_days_after_sending(days: int, listed: bool) -> None:
    found = candidate(customer(quotes=(quote(days),)), SETTINGS, TODAY)

    assert (found is not None) is listed


def test_only_a_quote_still_awaiting_a_response_counts() -> None:
    assert candidate(customer(quotes=(quote(60, status="approved"),)), SETTINGS, TODAY) is None


@pytest.mark.parametrize(
    ("last", "listed"),
    [
        (date(2026, 1, 30), False),  # not yet 10 months
        (date(2026, 1, 29), True),
        (date(2024, 11, 29), True),
        (date(2024, 11, 28), False),  # over 24 months
    ],
)
def test_a_customer_is_due_10_to_24_months_after_the_last_visit(last: date, listed: bool) -> None:
    found = candidate(customer(completed=(last,)), SETTINGS, TODAY)

    assert (found is not None) is listed


def test_a_later_visit_means_the_customer_is_not_due() -> None:
    assert candidate(customer(completed=(ago(400), ago(40))), SETTINGS, TODAY) is None


def test_a_past_customer_is_worth_the_tune_up_price() -> None:
    found = candidate(customer(completed=(ago(500), ago(400))), SETTINGS, TODAY)

    assert (found.list, found.value, found.last_service) == (
        PAST,
        SETTINGS.reactivation.tune_up_price,
        ago(400),
    )


def test_on_both_lists_the_biggest_stale_quote_wins() -> None:
    who = customer(quotes=(quote(60, 5000), quote(90, 9000)), completed=(ago(400),))

    found = candidate(who, SETTINGS, TODAY)

    assert (found.list, found.value, found.quote.total) == (STALE, 9000, 9000)


def test_a_clean_candidate_is_not_skipped() -> None:
    assert reason(customer(quotes=(quote(60),))) is None


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"archived": True}, "archived in Jobber"),
        ({"tags": frozenset({"Do-Not-Contact"})}, "do not contact"),
        ({"open_work": True}, "open job or upcoming visit"),
        ({"quotes": (quote(60), quote(10))}, "quote under 30 days old"),
        ({"email": None}, "no email"),
        ({"partial": True}, "too much history to check"),
    ],
)
def test_each_skip_rule(changes: dict, expected: str) -> None:
    assert reason(replace(customer(quotes=(quote(60),)), **changes)) == expected


def test_a_draft_made_this_month_is_a_recent_quote() -> None:
    draft = Quote("quote-draft", "draft", 700, None, ago(3))

    assert reason(customer(quotes=(quote(60), draft))) == "quote under 30 days old"


def test_dnd_in_ghl_skips() -> None:
    assert reason(customer(quotes=(quote(60),)), dnd=True) == "do not contact"


@pytest.mark.parametrize(("days", "skipped"), [(89, True), (90, False)])
def test_no_second_campaign_within_90_days(days: int, skipped: bool) -> None:
    found = reason(customer(quotes=(quote(60),)), campaign=ago(days))

    assert (found == "in a campaign in the last 90 days") is skipped


def test_the_first_rule_that_applies_is_the_reason() -> None:
    who = customer(
        quotes=(quote(60),), email=None, open_work=True, tags=frozenset({"do-not-contact"})
    )

    assert reason(who) == "do not contact"
    assert reason(replace(who, tags=frozenset())) == "open job or upcoming visit"


def node(**parts: list[dict]) -> dict:
    """A client as Jobber answers: see reactivation/lists.py's query."""
    connections = {
        name: {"nodes": parts.get(name, []), "pageInfo": {"hasNextPage": False}}
        for name in ("tags", "quotes", "jobs", "requests")
    }
    return {
        "id": "client-1",
        "firstName": "Alex",
        "lastName": "Archer",
        "isArchived": False,
        "emails": [
            {"address": "old@example.com", "primary": False},
            {"address": " Me+Q01@Example.com ", "primary": True},
        ],
        **connections,
    }


def job(completed: str | None, status: str = "requires_invoicing") -> dict:
    return {"completedAt": completed, "jobStatus": status}


def request(start: str | None, done: bool = False, status: str = "upcoming") -> dict:
    assessment = start and {"startAt": start, "isComplete": done, "completedAt": None}
    if done:
        assessment["completedAt"] = start
    return {"requestStatus": status, "assessment": assessment}


def test_jobbers_answer_becomes_a_customer() -> None:
    answer = node(
        tags=[{"label": "vip"}],
        # 02:00 UTC is still the evening before in New York.
        jobs=[job("2025-06-02T02:00:00Z")],
        quotes=[
            {
                "id": "quote-1",
                "quoteStatus": "awaiting_response",
                "sentAt": "2026-09-01T16:00:00Z",
                "createdAt": "2026-11-29T16:00:00Z",
                "amounts": {"total": 4200.0},
            }
        ],
        requests=[request("2025-07-01T15:00:00Z", done=True, status="completed")],
    )

    found = to_customer(answer, SETTINGS, NOW)

    assert found.email == "me+q01@example.com"
    assert found.tags == {"vip"}
    assert found.completed == (date(2025, 6, 1), date(2025, 7, 1))
    assert found.quotes[0] == Quote(
        "quote-1", "awaiting_response", 4200.0, date(2026, 9, 1), date(2026, 11, 29)
    )
    assert (found.open_work, found.partial) == (False, False)


@pytest.mark.parametrize(
    ("parts", "open_work"),
    [
        ({"jobs": [job(None, "upcoming")]}, True),
        ({"jobs": [job(None, "archived")]}, False),
        ({"requests": [request("2027-01-05T15:00:00Z")]}, True),
        ({"requests": [request("2027-01-05T15:00:00Z", status="archived")]}, False),
        ({"requests": [request("2026-01-05T15:00:00Z")]}, False),  # long past
        ({"requests": [request(None, status="new")]}, False),
    ],
)
def test_open_jobs_and_upcoming_visits_are_open_work(parts: dict, open_work: bool) -> None:
    assert to_customer(node(**parts), SETTINGS, NOW).open_work is open_work


def test_a_client_with_more_history_than_one_page_is_marked_partial() -> None:
    answer = node()
    answer["jobs"]["pageInfo"]["hasNextPage"] = True

    assert to_customer(answer, SETTINGS, NOW).partial
