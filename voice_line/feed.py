"""The public calendar feed: what a stranger may see of the demo bookings."""

import re
from datetime import datetime
from hashlib import sha256

from booking_core.safety import find_hazard
from booking_core.settings import Settings, VoiceBoard
from booking_core.store import Booking, Store

MAX_VISITS = 50
LABELS = {
    "emergency": "Emergency repair",
    "repair": "Repair visit",
    "tune_up": "Tune-up",
    "estimate": "Estimate",
}
FEED_PATH = "/calendar.json"
HIDDEN = "Issue noted, kept off the public page"
# Digits, a leftover mask or street, an address, a link or a name-like word: not shown.
UNSAFE = re.compile(r"\d{3,}|\*\*\*|\[street\]|@|https?:|www\.", re.IGNORECASE)
WORD = re.compile(r"[A-Za-z][A-Za-z'’]*")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def feed_id(key: str) -> str:
    return sha256(key.encode()).hexdigest()[:12]


def has_unknown_capital(text: str, allowed: tuple[str, ...]) -> bool:
    """A capitalised word that is not the first of its sentence and not on the list."""
    ok = {word.casefold() for word in allowed}
    for sentence in SENTENCE_END.split(text):
        for word in WORD.findall(sentence)[1:]:
            if word[0].isupper() and word.casefold() not in ok:
                return True
    return False


def cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit - 1]
    return head.rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def public_details(summary: str, board: VoiceBoard) -> str | None:
    """The issue line for the page, HIDDEN when it looks unsafe, None to leave it out."""
    text = " ".join(summary.split())
    if not board.show_details or not text:
        return None
    if (
        UNSAFE.search(text)
        or find_hazard(text, board.blocked_words)
        or has_unknown_capital(text, board.capitalised_ok)
    ):
        return HIDDEN
    return cut(text, board.detail_chars)


def visit_json(booking: Booking, board: VoiceBoard) -> dict[str, str]:
    """No names, phones, addresses, Jobber IDs, caller hash or the booking key."""
    visit = {
        "id": feed_id(booking.idempotency_key),
        "label": LABELS.get(booking.visit_type, "Visit"),
        "start": booking.start_at,
        "end": booking.end_at,
    }
    if details := public_details(booking.summary, board):
        visit["details"] = details
    if booking.moved_from:
        visit["moved_from"] = booking.moved_from
    return visit


def build_feed(store: Store, settings: Settings, now: datetime) -> dict[str, object]:
    upcoming = [
        b
        for b in store.demo_bookings()
        if not b.cancelled and datetime.fromisoformat(b.end_at) > now
    ]
    upcoming.sort(key=lambda booking: datetime.fromisoformat(booking.start_at))
    return {
        "timezone": settings.timezone,
        "hours": {
            day: [start.strftime("%H:%M"), end.strftime("%H:%M")]
            for day, (start, end) in settings.hours.items()
        },
        "visits": [visit_json(b, settings.voice_board) for b in upcoming[:MAX_VISITS]],
    }
