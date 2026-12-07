"""Demo 2's two lists: who Jobber says is due, and who a skip rule keeps off.

Fields from the API schema, version 2026-09-25: Client, Job, Request, Assessment."""

from calendar import monthrange
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta

from booking_core.jobber import JobberClient
from booking_core.quotes import (
    AWAITING,
    QUOTE_FIELDS,
    Quote,
    awaiting_clients,
    local_date,
    to_quote,
)
from booking_core.settings import Settings
from booking_core.store import CampaignContact, Store
from reactivation.ghl import Board, find_contact, queue
from scripts.ghl import Ghl, dnd_on

STALE = "stale_quote"
PAST = "past_customer"
DNC_TAG = "do-not-contact"
PARTS = ("tags", "quotes", "jobs", "requests")

COMPLETED = """
query CompletedJobs($filter: JobFilterAttributes, $after: String) {
  jobs(filter: $filter, first: 50, after: $after) {
    nodes { client { id } }
    pageInfo { endCursor hasNextPage }
  }
}"""
HISTORY = f"""
query History($id: EncodedId!) {{
  client(id: $id) {{
    id firstName lastName isArchived
    emails {{ address primary }}
    tags(first: 50) {{ nodes {{ label }} pageInfo {{ hasNextPage }} }}
    quotes(first: 50) {{ nodes {{ {QUOTE_FIELDS} }} pageInfo {{ hasNextPage }} }}
    jobs(first: 50) {{ nodes {{ completedAt jobStatus }} pageInfo {{ hasNextPage }} }}
    requests(first: 50) {{
      nodes {{ requestStatus assessment {{ startAt isComplete completedAt }} }}
      pageInfo {{ hasNextPage }}
    }}
  }}
}}"""


@dataclass(frozen=True)
class Customer:
    """A Jobber client and the history the rules read."""

    client_id: str
    first_name: str
    last_name: str
    email: str | None  # lowercase
    tags: frozenset[str] = frozenset()
    archived: bool = False
    quotes: tuple[Quote, ...] = ()
    completed: tuple[date, ...] = ()  # finished jobs and visits
    open_work: bool = False
    partial: bool = False  # more history than was read


@dataclass(frozen=True)
class Candidate:
    customer: Customer
    list: str  # STALE or PAST
    value: float  # the opportunity's
    quote: Quote | None = None
    last_service: date | None = None


@dataclass(frozen=True)
class Report:
    queued: Counter[str] = field(default_factory=Counter)  # by list
    skipped: Counter[str] = field(default_factory=Counter)  # by reason


def months_before(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def candidate(customer: Customer, settings: Settings, today: date) -> Candidate | None:
    """The list this client belongs on, before any skip rule. A stale quote wins."""
    rules = settings.reactivation
    youngest, oldest = rules.stale_quote_days
    stale = [
        quote
        for quote in customer.quotes
        if quote.status == AWAITING
        and quote.sent
        and youngest <= (today - quote.sent).days <= oldest
    ]
    if stale:
        best = max(stale, key=lambda quote: quote.total)
        return Candidate(customer, STALE, best.total, quote=best)
    nearest, furthest = rules.past_client_months
    last = max(customer.completed, default=None)
    if last and months_before(today, furthest) <= last <= months_before(today, nearest):
        return Candidate(customer, PAST, rules.tune_up_price, last_service=last)
    return None


def skip_reason(
    found: Candidate,
    settings: Settings,
    today: date,
    *,
    ghl_dnd: bool,
    last_campaign: date | None,
) -> str | None:
    """The first rule that keeps this client off the lists, or None."""
    customer = found.customer
    recent = settings.reactivation.stale_quote_days[0]
    cooldown = settings.reactivation.recontact_cooldown_days
    # An unread tag or job could be the one that rules them out.
    if customer.partial:
        return "too much history to check"
    if customer.archived:
        return "archived in Jobber"
    if ghl_dnd or DNC_TAG in {tag.strip().lower() for tag in customer.tags}:
        return "do not contact"
    if customer.open_work:
        return "open job or upcoming visit"
    if any(
        quote.status != "archived" and (today - (quote.sent or quote.created)).days < recent
        for quote in customer.quotes
    ):
        return f"quote under {recent} days old"
    if last_campaign and (today - last_campaign).days < cooldown:
        return f"in a campaign in the last {cooldown} days"
    if not customer.email:
        return "no email"
    return None


def to_customer(node: dict, settings: Settings, now: datetime) -> Customer:
    tz = settings.tz
    emails = sorted(node["emails"], key=lambda email: not email["primary"])
    jobs = node["jobs"]["nodes"]
    requests = node["requests"]["nodes"]
    visits = [request["assessment"] for request in requests if request["assessment"]]
    completed = [job["completedAt"] for job in jobs] + [visit["completedAt"] for visit in visits]
    open_job = any(not job["completedAt"] and job["jobStatus"] != "archived" for job in jobs)
    upcoming = any(
        (visit := request["assessment"])
        and request["requestStatus"] != "archived"
        and not visit["isComplete"]
        and visit["startAt"]
        and datetime.fromisoformat(visit["startAt"]) >= now
        for request in requests
    )
    return Customer(
        node["id"],
        node["firstName"],
        node["lastName"],
        next((e["address"].strip().lower() for e in emails if e["address"].strip()), None),
        frozenset(tag["label"] for tag in node["tags"]["nodes"]),
        node["isArchived"],
        tuple(to_quote(quote, tz) for quote in node["quotes"]["nodes"]),
        tuple(sorted(local_date(text, tz) for text in completed if text)),
        open_job or upcoming,
        any(node[part]["pageInfo"]["hasNextPage"] for part in PARTS),
    )


async def customers(
    jobber: JobberClient, settings: Settings, now: datetime
) -> Sequence[Customer]:
    """Everyone with a quote or a finished job old enough to matter, with their history."""
    today = now.astimezone(settings.tz).date()
    rules = settings.reactivation

    def midnight(day: date) -> datetime:
        return datetime.combine(day, time(), tzinfo=settings.tz)

    # A day wider than the rules at each end: `candidate` does the exact check.
    youngest, oldest = rules.stale_quote_days
    quoted = await awaiting_clients(
        jobber,
        midnight(today - timedelta(days=oldest + 1)),
        midnight(today - timedelta(days=youngest - 2)),
    )
    nearest, furthest = rules.past_client_months
    window = {
        "after": midnight(months_before(today, furthest) - timedelta(days=1)).isoformat(),
        "before": midnight(months_before(today, nearest) + timedelta(days=2)).isoformat(),
    }
    jobs = await jobber.every_node(COMPLETED, {"filter": {"completedAt": window}}, ("jobs",))
    ids = dict.fromkeys(quoted + [job["client"]["id"] for job in jobs])
    found = []
    for client_id in ids:
        node = (await jobber.gql(HISTORY, {"id": client_id}))["client"]
        if node:
            found.append(to_customer(node, settings, now))
    return found


def last_campaign(
    store: Store, client_id: str, contact_id: str | None, settings: Settings
) -> date | None:
    rows = store.campaign(client_id, contact_id)
    times = [row.released_at or row.queued_at for row in rows]
    return max((local_date(text, settings.tz) for text in times), default=None)


def with_namesakes(listed: Candidate, people: Sequence[Customer]) -> Candidate:
    """For the skip rules: every record read with this email counts, as one person's."""
    email = listed.customer.email
    same = [person for person in people if email and person.email == email]
    if not same:
        return listed
    merged = replace(
        listed.customer,
        tags=frozenset().union(*(person.tags for person in same)),
        quotes=tuple(quote for person in same for quote in person.quotes),
        open_work=any(person.open_work for person in same),
        partial=any(person.partial for person in same),
    )
    return replace(listed, customer=merged)


async def build_lists(
    people: Sequence[Customer],
    board: Board,
    ghl: Ghl,
    store: Store,
    settings: Settings,
    now: datetime,
) -> Report:
    """Queues in GHL everyone the rules let through. Safe to run again."""
    today = now.astimezone(settings.tz).date()
    report = Report()
    found = [c for person in people if (c := candidate(person, settings, today))]
    # Quotes first, biggest first: of two clients with one email, that one is listed.
    found.sort(key=lambda c: (c.list != STALE, -c.value, c.customer.client_id))
    emails: set[str] = set()

    def skip(client_id: str, reason: str) -> None:
        report.skipped[reason] += 1
        store.log_skip(client_id, reason, now.isoformat())

    for listed in found:
        client_id, email = listed.customer.client_id, listed.customer.email
        if email in emails:
            skip(client_id, "email shared with another listed client")
            continue
        if email:
            emails.add(email)
        contact = await find_contact(ghl, email) if email else None
        contact_id = contact["id"] if contact else None
        before = last_campaign(store, client_id, contact_id, settings)
        reason = skip_reason(
            with_namesakes(listed, people),
            settings,
            today,
            ghl_dnd=bool(contact) and dnd_on(contact),
            last_campaign=before,
        )
        if reason:
            skip(client_id, reason)
            continue
        contact_id = await queue(ghl, board, listed, contact_id, restart=before is not None)
        if contact_id is None:
            skip(client_id, "already further along in the pipeline")
            continue
        # Saved only once GHL has it: a run that broke off is finished by the next.
        store.save_campaign(
            CampaignContact(
                contact_id,
                client_id,
                listed.quote.id if listed.quote else "",
                listed.list,
                listed.value,
                now.isoformat(),
            )
        )
        report.queued[listed.list] += 1
    return report
