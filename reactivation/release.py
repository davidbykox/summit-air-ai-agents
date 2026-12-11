"""`make release`: the quote-approved stop, then the day's batch. Safe to run again.

A queued contact who has since approved a quote in Jobber, the queued one or any other, is
tagged quote-won and has the opportunity moved to Won. Then, from `release_after` until quiet
hours, up to `daily_cap` contacts a day are tagged react-start. That tag starts GHL's email
sequence, so a run can send email."""

import asyncio
import logging
import os
import sys
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

import httpx

from booking_core.jobber import JobberClient, JobberError
from booking_core.quotes import Approval, ApprovalBook, JobberQuotes, local_date
from booking_core.settings import Settings
from booking_core.store import CampaignContact, Store
from reactivation.ghl import (
    START_TAG,
    WON_TAG,
    Board,
    board,
    mark_won,
    opportunity,
    upsert_contact,
)
from reactivation.lists import (
    STALE,
    Candidate,
    Customer,
    candidate,
    customers,
    skip_reason,
    with_namesakes,
)
from scripts.ghl import Ghl, GhlError, dnd_on

# Any of these means a person, or an earlier answer, has the contact.
HOLD_TAGS = (WON_TAG, "ai-paused", "needs-human", "emergency", "stop-requested")
EVERY_SECONDS = 3600
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Checked:
    checked: int
    won: int
    problems: tuple[str, ...] = ()
    unrecorded: frozenset[str] = frozenset()  # contacts who bought, not yet marked in GHL


def sales(
    approved: Sequence[Approval], rows: Sequence[CampaignContact], window: timedelta
) -> list[Approval]:
    """The approvals that win these rows: a queued quote, or any other of that client's
    approved within the window after queueing, so an older or much later sale is not counted."""
    queued = {(row.jobber_client_id, row.quote_id) for row in rows}
    rounds = [(row.jobber_client_id, datetime.fromisoformat(row.queued_at)) for row in rows]
    return [
        sale
        for sale in approved
        if (sale.client_id, sale.quote_id) in queued
        or (
            sale.at is not None
            and any(
                client_id == sale.client_id and start < sale.at <= start + window
                for client_id, start in rounds
            )
        )
    ]


async def check_quotes(
    quotes: ApprovalBook, target: Board, ghl: Ghl, store: Store, window: timedelta
) -> Checked:
    """One contact's failure is reported and left for the next run; the rest still happen."""
    contacts: dict[str, list[CampaignContact]] = {}
    for row in store.unwon():
        contacts.setdefault(row.ghl_contact_id, []).append(row)
    if not contacts:
        return Checked(0, 0)
    queued_at = (row.queued_at for rows in contacts.values() for row in rows)
    approved = await quotes.approvals(min(map(datetime.fromisoformat, queued_at)))
    won, problems, unrecorded = 0, [], set()
    for contact_id, rows in contacts.items():
        if not (found := sales(approved, rows, window)):
            continue
        try:
            await mark_won(ghl, target, contact_id, sum(sale.total for sale in found))
        except GhlError as error:
            problems.append(f"contact {contact_id}: {error}")
            unrecorded.add(contact_id)
            continue
        except Exception as error:  # a reply of an unknown shape must not stop the others
            # The type only: the message may hold a customer's details.
            problems.append(f"contact {contact_id}: {type(error).__name__}")
            unrecorded.add(contact_id)
            continue
        # Recorded only once GHL has it.
        sold_to = {sale.client_id for sale in found}
        for row in rows:
            if row.jobber_client_id in sold_to:
                store.mark_won(row)
        won += 1
    return Checked(len(contacts), won, tuple(problems), frozenset(unrecorded))


@dataclass(frozen=True)
class Released:
    started: int = 0
    held: Counter[str] = field(default_factory=Counter)  # by reason
    problems: tuple[str, ...] = ()


def sending_hours(settings: Settings, now: datetime) -> bool:
    local = now.astimezone(settings.tz).time()
    return local >= settings.reactivation.release_after and not settings.is_quiet(now)


def still_listed(
    customer: Customer, row: CampaignContact, settings: Settings, today: date
) -> Candidate | None:
    """The client as a candidate for what was queued: that quote, or a tune-up."""
    seen = customer
    if row.list == STALE:
        queued = tuple(quote for quote in customer.quotes if quote.id == row.quote_id)
        seen = replace(customer, quotes=queued)
    found = candidate(seen, settings, today)
    if found is None or found.list != row.list:
        return None
    return replace(found, customer=customer)


async def check_start(
    row: CampaignContact,
    people: Sequence[Customer],
    target: Board,
    ghl: Ghl,
    store: Store,
    settings: Settings,
    today: date,
) -> tuple[Candidate, set[str]] | str:
    """Who to start and the contact's tags, or why this row must not start now."""
    customer = next((p for p in people if p.client_id == row.jobber_client_id), None)
    listed = customer and still_listed(customer, row, settings, today)
    if not listed:
        return "no longer due"
    contact = await ghl.contact(row.ghl_contact_id)
    tags = set(contact.get("tags") or [])
    earlier = [
        local_date(other.released_at, settings.tz)
        for other in store.campaign(row.jobber_client_id, row.ghl_contact_id)
        if other.released_at
    ]
    reason = skip_reason(
        with_namesakes(listed, people),
        settings,
        today,
        ghl_dnd=dnd_on(contact),
        last_campaign=max(earlier, default=None),
    )
    if reason:
        return reason
    if (contact.get("email") or "").lower() != listed.customer.email:
        return "email changed"
    if held := next((tag for tag in HOLD_TAGS if tag in tags), None):
        return f"tagged {held}"
    found = await opportunity(ghl, target, row.ghl_contact_id)
    if not found or found["pipelineStageId"] != target.queued_id:
        return "no longer Queued"
    return listed, tags


async def release_batch(
    read_people: Callable[[], Awaitable[Sequence[Customer]]],
    target: Board,
    ghl: Ghl,
    store: Store,
    settings: Settings,
    now: datetime,
    bought: frozenset[str] = frozenset(),
) -> Released:
    """Starts the most valuable queued contacts, up to the day's cap. The skip rules run
    again on fresh data: a contact ruled out since queueing stays Queued. So does one in
    `bought`, who approved a quote that GHL does not show yet."""
    local = now.astimezone(settings.tz)
    today, cap = local.date(), settings.reactivation.daily_cap
    waiting = store.waiting()
    if not sending_hours(settings, now) or not waiting or store.released_on(today) >= cap:
        return Released()
    people = await read_people()
    started, held, problems = 0, Counter(), []
    for row in waiting:
        if store.released_on(today) >= cap:
            break
        try:
            if row.ghl_contact_id in bought:
                checked = "approved a quote"
            else:
                checked = await check_start(row, people, target, ghl, store, settings, today)
            if isinstance(checked, str):
                held[checked] += 1
                store.log_skip(row.jobber_client_id, checked, local.isoformat())
                continue
            listed, tags = checked
            # The emails read these fields, so they are written before the start.
            await upsert_contact(ghl, target, listed, restart=False)
            if START_TAG in tags:  # left by an earlier round: only adding it starts
                await ghl.remove_tags(row.ghl_contact_id, [START_TAG])
            # Claimed before the tag: a failure then sends too few, never too many.
            if not store.claim(row, local.isoformat(), cap):
                continue
            try:
                await ghl.add_tags(row.ghl_contact_id, [START_TAG])
            except GhlError as error:
                problems.append(
                    f"contact {row.ghl_contact_id} counted but maybe not started,"
                    f" check its {START_TAG} tag: {error}"
                )
                continue
            started += 1
        except GhlError as error:
            problems.append(f"contact {row.ghl_contact_id}: {error}")
        except Exception as error:  # the type only: the message may hold customer details
            problems.append(f"contact {row.ghl_contact_id}: {type(error).__name__}")
    return Released(started, held, tuple(problems))


async def run_once(
    jobber: JobberClient, ghl: Ghl, store: Store, settings: Settings
) -> tuple[Checked, Released]:
    """The approval check first: if Jobber cannot say who has bought, nobody is started."""
    target = await board(ghl)
    window = timedelta(days=settings.reactivation.credit_window_days)
    checked = await check_quotes(JobberQuotes(jobber, settings), target, ghl, store, window)
    now = settings.local_now()

    async def read() -> Sequence[Customer]:
        return await customers(jobber, settings, now)

    released = await release_batch(
        read, target, ghl, store, settings, now, checked.unrecorded
    )
    return checked, released


def summary(checked: Checked, released: Released) -> str:
    lines = [
        f"Contacts checked: {checked.checked}. Newly won: {checked.won}",
        f"Started: {released.started}. Held back: {sum(released.held.values())}",
    ]
    lines += [f"  {reason}: {count}" for reason, count in released.held.most_common()]
    if problems := checked.problems + released.problems:
        lines += ["problems:", *problems]
    return "\n".join(lines)


async def hourly(
    run: Callable[[], Awaitable[str]],
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    name: str = "release",
) -> None:
    """Runs now and every hour after. A failed run is logged and the next one tries."""
    while True:
        try:
            log.info("%s run\n%s", name, await run())
        except (JobberError, GhlError) as error:
            log.error("%s run failed: %s", name, error)
        except Exception as error:  # the type only: the message may hold customer details
            log.error("%s run failed: %s", name, type(error).__name__)
        await sleep(EVERY_SECONDS)


async def main() -> tuple[Checked, Released]:
    # Here, not at the top: the server imports this module to run it hourly.
    from server import JOBBER_TIMEOUT, SETTINGS_PATH, load_config, load_settings, required

    config = load_config(os.environ)
    token, location = (required(os.environ, name) for name in ("GHL_API_TOKEN", "GHL_LOCATION_ID"))
    settings = load_settings(SETTINGS_PATH)
    store = Store(config.db_path)
    async with httpx.AsyncClient(timeout=JOBBER_TIMEOUT) as http:
        ghl = Ghl(http, token, location)
        jobber = JobberClient(http, store, config.jobber, config.jobber_api_version)
        return await run_once(jobber, ghl, store, settings)


if __name__ == "__main__":
    try:
        checked, released = asyncio.run(main())
    except (ValueError, JobberError, GhlError) as error:
        sys.exit(f"the release run failed: {error}")
    print(summary(checked, released))
    if checked.problems or released.problems:
        sys.exit(1)
