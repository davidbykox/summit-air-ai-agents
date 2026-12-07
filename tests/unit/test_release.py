"""The quote-approved stop, against a fake Jobber and GHL."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from test_booking import SETTINGS
from test_build_lists import FakeGhl
from test_reconfirm import QUOTE, FakeQuotes, queued

from booking_core.jobber import JobberUnavailable
from booking_core.quotes import Approval, JobberQuotes, QuoteDesk
from booking_core.store import CampaignContact, Store
from reactivation.ghl import board
from reactivation.release import Checked, check_quotes


QUEUED_AT = datetime.fromisoformat("2026-11-29T09:00:00-05:00")  # as `queued` stamps it
LATER = QUEUED_AT + timedelta(hours=3)
EARLIER = QUEUED_AT - timedelta(days=400)


class FakeApprovals:
    """What Jobber answers when asked for the quotes approved lately."""

    def __init__(self) -> None:
        self.approved: list[Approval] = []
        self.asked: list[datetime] = []
        self.down = False

    async def approvals(self, since: datetime) -> list[Approval]:
        self.asked.append(since)
        if self.down:
            raise JobberUnavailable("timed out")
        return list(self.approved)


class Campaign:
    """Two queued stale quotes and a past customer, as `make lists` leaves them."""

    def __init__(self, tmp_path: Path) -> None:
        self.store = Store(tmp_path / "release.db")
        self.ghl = FakeGhl()
        self.refused: set[str] = set()  # opportunities GHL will not update
        self.garbled: set[str] = set()  # contacts whose opportunity search makes no sense
        self.quotes = FakeApprovals()
        self.add(1, queued("client-A", "quote-A", "contact-1"))
        self.add(2, queued("client-B", "quote-B", "contact-2"))
        past = CampaignContact(
            "contact-3", "client-C", "", "past_customer", 129.0, "2026-11-29T09:00:00-05:00"
        )
        self.add(3, past)

    def approve(
        self, quote_id: str, client_id: str, total: float = 8200.0, at: datetime | None = LATER
    ) -> None:
        self.quotes.approved.append(Approval(quote_id, client_id, total, at))

    def add(self, number: int, row: CampaignContact) -> None:
        self.store.save_campaign(row)
        self.ghl.contacts[f"me+{number}@example.com"] = {
            "id": row.ghl_contact_id,
            "tags": ["react"],
        }
        self.ghl.opportunities.append(
            {
                "id": f"opp-{number}",
                "contactId": row.ghl_contact_id,
                "pipelineStageId": "stage-Booked",
                "status": "open",
                "monetaryValue": row.value,
            }
        )

    def check(self) -> Checked:
        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.params.get("contact_id") in self.garbled:
                return httpx.Response(200, json={"meta": {}})
            if request.method == "PUT" and request.url.path[-5:] in self.refused:
                return httpx.Response(422, json={})
            return self.ghl.handle(request)

        async def run() -> Checked:
            ghl = self.ghl.client()
            ghl.http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            window = timedelta(days=SETTINGS.reactivation.credit_window_days)
            return await check_quotes(self.quotes, await board(ghl), ghl, self.store, window)

        return asyncio.run(run())

    def tags(self, number: int) -> list[str]:
        return self.ghl.contacts[f"me+{number}@example.com"]["tags"]

    def opportunity(self, number: int) -> tuple[str, str, float]:
        found = self.ghl.opportunities[number - 1]
        return found["pipelineStageId"], found["status"], found["monetaryValue"]

    def outcome(self, client_id: str) -> str | None:
        return self.store.campaign(client_id)[0].outcome


@pytest.fixture
def campaign(tmp_path: Path) -> Campaign:
    return Campaign(tmp_path)


def test_an_approved_quote_stops_the_emails_and_is_won(campaign: Campaign) -> None:
    campaign.approve("quote-B", "client-B", 9400.0)

    assert campaign.check() == Checked(checked=3, won=1)

    assert campaign.tags(2) == ["quote-won", "react"]
    assert campaign.opportunity(2) == ("stage-Won", "won", 9400.0)
    assert campaign.outcome("client-B") == "won"
    assert campaign.tags(1) == ["react"]
    assert campaign.opportunity(1) == ("stage-Booked", "open", 8200.0)


def test_nothing_approved_changes_nothing(campaign: Campaign) -> None:
    assert campaign.check() == Checked(checked=3, won=0)
    assert campaign.ghl.writes == []
    assert campaign.quotes.asked == [QUEUED_AT]


@pytest.mark.parametrize(
    ("number", "client_id"), [(1, "client-A"), (3, "client-C")], ids=["stale quote", "past"]
)
def test_another_quote_of_theirs_approved_after_queueing_is_won_at_its_total(
    campaign: Campaign, number: int, client_id: str
) -> None:
    campaign.approve("quote-new", client_id, 5100.0)

    assert campaign.check().won == 1

    assert "quote-won" in campaign.tags(number)
    assert campaign.opportunity(number) == ("stage-Won", "won", 5100.0)
    assert campaign.outcome(client_id) == "won"


@pytest.mark.parametrize("at", [EARLIER, QUEUED_AT, None], ids=["before", "at", "unknown"])
def test_another_quote_not_approved_after_queueing_is_not_the_campaigns(
    campaign: Campaign, at: datetime | None
) -> None:
    campaign.approve("quote-old", "client-A", at=at)

    assert campaign.check().won == 0
    assert campaign.ghl.writes == []


@pytest.mark.parametrize(
    ("after", "won"),
    [(timedelta(days=90), 1), (timedelta(days=90, seconds=1), 0)],
    ids=["last moment", "too late"],
)
def test_another_quote_counts_only_within_90_days_of_queueing(
    campaign: Campaign, after: timedelta, won: int
) -> None:
    campaign.approve("quote-new", "client-A", at=QUEUED_AT + after)

    assert campaign.check().won == won


def test_the_queued_quote_counts_however_late_it_is_approved(campaign: Campaign) -> None:
    campaign.approve("quote-A", "client-A", at=QUEUED_AT + timedelta(days=400))

    assert campaign.check().won == 1


@pytest.mark.parametrize(("days", "won"), [(30, 1), (-100, 0)], ids=["new round", "between"])
def test_each_round_opens_its_own_90_days(campaign: Campaign, days: int, won: int) -> None:
    first = (QUEUED_AT - timedelta(days=200)).isoformat()
    earlier = queued("client-A", "quote-first", "contact-1")
    campaign.store.save_campaign(replace(earlier, queued_at=first))
    campaign.approve("quote-new", "client-A", at=QUEUED_AT + timedelta(days=days))

    assert campaign.check().won == won


def test_the_queued_quote_counts_even_if_jobber_gives_no_time(campaign: Campaign) -> None:
    campaign.approve("quote-A", "client-A", at=None)

    assert campaign.check().won == 1


def test_a_stranger_approving_a_quote_changes_nothing(campaign: Campaign) -> None:
    campaign.approve("quote-new", "client-Z")

    assert campaign.check().won == 0
    assert campaign.ghl.writes == []


def test_two_quotes_approved_together_are_both_counted(campaign: Campaign) -> None:
    campaign.store.save_campaign(queued("client-A", "quote-A2", "contact-1"))
    campaign.approve("quote-A", "client-A", 7900.0)
    campaign.approve("quote-new", "client-A", 600.0)

    assert campaign.check().won == 1

    assert campaign.opportunity(1) == ("stage-Won", "won", 8500.0)
    assert [row.outcome for row in campaign.store.campaign("client-A")] == ["won", "won"]


def test_a_won_contact_is_not_checked_or_written_again(campaign: Campaign) -> None:
    campaign.approve("quote-A", "client-A")
    campaign.check()
    writes = len(campaign.ghl.writes)

    assert campaign.check() == Checked(checked=2, won=0)
    assert len(campaign.ghl.writes) == writes


def test_one_contact_ghl_refuses_is_retried_and_does_not_hold_up_the_rest(
    campaign: Campaign,
) -> None:
    campaign.approve("quote-A", "client-A")
    campaign.approve("quote-B", "client-B")
    campaign.refused = {"opp-1"}

    first = campaign.check()

    assert (first.won, len(first.problems)) == (1, 1)
    assert "quote-won" in campaign.tags(1)  # the emails stop even so
    assert first.unrecorded == {"contact-1"}  # nor does the batch start them
    assert (campaign.outcome("client-A"), campaign.outcome("client-B")) == (None, "won")

    campaign.refused = set()
    assert campaign.check() == Checked(checked=2, won=1)
    assert campaign.opportunity(1)[1] == "won"


def test_a_contact_with_no_opportunity_is_tagged_and_reported(campaign: Campaign) -> None:
    campaign.approve("quote-A", "client-A")
    del campaign.ghl.opportunities[0]

    report = campaign.check()

    assert report.won == 0 and "contact-1" in report.problems[0]
    assert "quote-won" in campaign.tags(1)
    assert campaign.outcome("client-A") is None


def test_a_reply_of_an_unknown_shape_does_not_hold_up_the_rest(campaign: Campaign) -> None:
    campaign.approve("quote-A", "client-A")
    campaign.approve("quote-B", "client-B")
    campaign.garbled = {"contact-1"}

    report = campaign.check()

    assert report.won == 1 and "contact-1: KeyError" in report.problems[0]
    assert "quote-won" in campaign.tags(2)


def test_if_jobber_cannot_be_read_the_run_fails_and_writes_nothing(campaign: Campaign) -> None:
    campaign.quotes.down = True

    with pytest.raises(JobberUnavailable):
        campaign.check()
    assert campaign.ghl.writes == []


def test_a_quote_approved_after_a_no_is_still_won(campaign: Campaign) -> None:
    campaign.store.close_lost("contact-1", "client-A", "quote-A", "price")
    campaign.approve("quote-A", "client-A")

    campaign.check()

    assert campaign.outcome("client-A") == "won"
    assert campaign.store.campaign("client-A")[0].lost_reason is None


def approved_node(quote_id: str, approved: str | None, converted: str | None) -> dict:
    return {
        "id": quote_id,
        "client": {"id": "client-A"},
        "amounts": {"total": 5100.0},
        "lastTransitioned": {"approvedAt": approved, "convertedAt": converted},
    }


def test_jobber_is_asked_for_both_kinds_of_approved_quote(wire: Callable) -> None:
    def page(*nodes: dict) -> dict:
        info = {"endCursor": None, "hasNextPage": False}
        return {"quotes": {"nodes": list(nodes), "pageInfo": info}}

    jobber = wire(
        # Approved long ago and converted since: the approval is what counts.
        page(approved_node("q1", "2026-11-30T15:00:00Z", None)),
        page(
            approved_node("q2", "2025-01-02T15:00:00Z", "2026-11-30T15:00:00Z"),
            approved_node("q3", None, "2026-11-30T16:00:00Z"),
        ),
    )

    found = asyncio.run(JobberQuotes(jobber.client, SETTINGS).approvals(QUEUED_AT))

    assert [(a.quote_id, a.at and a.at.isoformat()) for a in found] == [
        ("q1", "2026-11-30T15:00:00+00:00"),
        ("q2", "2025-01-02T15:00:00+00:00"),
        ("q3", "2026-11-30T16:00:00+00:00"),
    ]
    filters = [sent["variables"]["filter"] for sent in jobber.sent]
    assert [wanted["status"] for wanted in filters] == ["approved", "converted"]
    # A day early, in case the two clocks disagree.
    assert filters[0]["updatedAt"] == {"after": "2026-11-28T09:00:00-05:00"}


def test_a_quote_converted_between_the_two_reads_counts_once(wire: Callable) -> None:
    node = approved_node("q1", "2026-11-30T15:00:00Z", None)
    page = {"quotes": {"nodes": [node], "pageInfo": {"endCursor": None, "hasNextPage": False}}}
    jobber = wire(page, page)

    found = asyncio.run(JobberQuotes(jobber.client, SETTINGS).approvals(QUEUED_AT))

    assert [approval.quote_id for approval in found] == ["q1"]


@pytest.mark.parametrize("target", [{"quote_id": "quote-A"}, {"client_id": "client-A"}])
def test_a_won_quote_cannot_be_closed_as_lost(campaign: Campaign, target: dict) -> None:
    campaign.approve("quote-A", "client-A")
    campaign.check()
    desk = QuoteDesk(FakeQuotes(QUOTE), campaign.store, SETTINGS)

    reply = asyncio.run(desk.close_lost("contact-1", "price", **target))

    assert reply == {"ok": False, "error": "QUOTE_CLOSED"}
    assert campaign.outcome("client-A") == "won"
