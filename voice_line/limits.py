"""Call limits for the public phone line, applied by Retell's inbound webhook."""

import hmac
import re
from datetime import datetime, timedelta, timezone

from booking_core.settings import VoiceLimits
from booking_core.store import Store

WINDOW = timedelta(hours=24)
CALL_MAP_HOURS = 1  # a call lasts 5 minutes at most; the booking row keeps the hash after that
MAX_CALL_ID_CHARS = 128
STAMP = "%Y-%m-%dT%H:%M:%S"


def who(key: bytes, number: str | None) -> str:
    """A keyed hash, so the database never holds a phone number. '' = a hidden number."""
    return hmac.digest(key, number.encode(), "sha256").hex() if number else ""


def good_call_id(value: object) -> str | None:
    """A real call id: not empty, not an unfilled {{template}}, not something odd."""
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_CALL_ID_CHARS:
        return None
    return None if re.search(r"[{}\s]", value) else value


def allow_call(
    store: Store,
    key: bytes,
    number: str | None,
    now: datetime,
    limits: VoiceLimits,
    call_id: str | None = None,
) -> bool:
    """True and counted if the call may go ahead. A refused call is not counted, and
    a retry of a call already let in (same call_id) is let in again, not counted twice."""
    if call_id and store.call_seen(call_id):
        return True
    utc = now.astimezone(timezone.utc)
    since = (utc - WINDOW).strftime(STAMP)
    caller = who(key, number)
    if store.count_inbound(since) >= limits.calls_per_day:
        return False
    # A hidden number is one bucket for everybody, so only the daily total limits it.
    if caller and store.count_inbound(since, caller) >= limits.calls_per_number_per_day:
        return False
    store.add_inbound(caller, utc.strftime(STAMP), since)
    if call_id:
        forget = (utc - timedelta(hours=CALL_MAP_HOURS)).strftime(STAMP)
        store.remember_call(call_id, caller, utc.strftime(STAMP), forget)
    return True
