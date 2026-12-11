"""Call limits for the public phone line, applied by Retell's inbound webhook."""

import hmac
from datetime import datetime, timedelta, timezone

from booking_core.settings import VoiceLimits
from booking_core.store import Store

WINDOW = timedelta(hours=24)
STAMP = "%Y-%m-%dT%H:%M:%S"


def who(key: bytes, number: str | None) -> str:
    """A keyed hash, so the database never holds a phone number. '' = a hidden number."""
    return hmac.digest(key, number.encode(), "sha256").hex() if number else ""


def allow_call(
    store: Store, key: bytes, number: str | None, now: datetime, limits: VoiceLimits
) -> bool:
    """True and counted if the call may go ahead. A refused call is not counted."""
    utc = now.astimezone(timezone.utc)
    since = (utc - WINDOW).strftime(STAMP)
    caller = who(key, number)
    if store.count_inbound(since) >= limits.calls_per_day:
        return False
    # A hidden number is one bucket for everybody, so only the daily total limits it.
    if caller and store.count_inbound(since, caller) >= limits.calls_per_number_per_day:
        return False
    store.add_inbound(caller, utc.strftime(STAMP), since)
    return True
