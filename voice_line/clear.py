"""Clears the visits demo calls booked, so strangers' test bookings never pile up."""

import logging
from datetime import datetime, timedelta, timezone

from booking_core.jobber import JobberClient, JobberError, JobberUnavailable
from booking_core.schedule import ARCHIVE_REQUEST, CLOSE_JOB
from booking_core.store import Store
from scripts.jobber_cleanup import cleanup

KEEP_HOURS = 24
log = logging.getLogger("summit")


async def clear_old_calls(jobber: JobberClient, store: Store, now: datetime) -> str:
    """Closes bookings made over KEEP_HOURS ago in Jobber, then forgets them here.

    Jobber unreachable stops the run with the rows kept, so the next run tries again."""
    leftovers = await close_leftovers(jobber, store)
    cutoff = (now.astimezone(timezone.utc) - timedelta(hours=KEEP_HOURS)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    old = store.bookings_made_before(cutoff)
    refused = await cleanup(jobber, old, ())
    # A refused item is logged, not retried forever.
    store.forget_bookings([booking.idempotency_key for booking in old])
    summary = f"cleared {len(old)} bookings, {leftovers} moved leftovers"
    return f"{summary}; refused: {'; '.join(refused)}" if refused else summary


async def close_leftovers(jobber: JobberClient, store: Store) -> int:
    """Removes the old visits that moves could not remove. Jobber down keeps them queued."""
    stale = store.stale_items()
    for parent_id, kind in stale:
        try:
            await jobber.gql(CLOSE_JOB if kind == "job" else ARCHIVE_REQUEST, {"id": parent_id})
        except JobberUnavailable:
            raise
        except JobberError as error:
            log.warning("leftover %s %s refused: %s", kind, parent_id, error)  # not retried
        store.forget_stale(parent_id)
    return len(stale)
