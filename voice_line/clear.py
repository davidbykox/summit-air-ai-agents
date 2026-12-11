"""Clears the visits demo calls booked, so strangers' test bookings never pile up."""

from datetime import datetime, timedelta, timezone

from booking_core.jobber import JobberClient
from booking_core.store import Store
from scripts.jobber_cleanup import cleanup

KEEP_HOURS = 24


async def clear_old_calls(jobber: JobberClient, store: Store, now: datetime) -> str:
    """Closes bookings made over KEEP_HOURS ago in Jobber, then forgets them here.

    Jobber unreachable stops the run with the rows kept, so the next run tries again."""
    cutoff = (now.astimezone(timezone.utc) - timedelta(hours=KEEP_HOURS)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    old = store.bookings_made_before(cutoff)
    refused = await cleanup(jobber, old, ())
    # A refused item is logged, not retried forever.
    store.forget_bookings([booking.idempotency_key for booking in old])
    summary = f"cleared {len(old)} bookings"
    return f"{summary}; refused: {'; '.join(refused)}" if refused else summary
