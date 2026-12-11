"""The public calendar feed: what a stranger may see of the demo bookings."""

from datetime import datetime
from hashlib import sha256

from booking_core.settings import Settings
from booking_core.store import Booking, Store

MAX_VISITS = 50
LABELS = {
    "emergency": "Emergency repair",
    "repair": "Repair visit",
    "tune_up": "Tune-up",
    "estimate": "Estimate",
}
FEED_PATH = "/calendar.json"


def visit_json(booking: Booking) -> dict[str, str]:
    """No names, phones, addresses, Jobber IDs or the booking key."""
    return {
        "id": sha256(booking.idempotency_key.encode()).hexdigest()[:12],
        "label": LABELS.get(booking.visit_type, "Visit"),
        "start": booking.start_at,
        "end": booking.end_at,
    }


def build_feed(store: Store, settings: Settings, now: datetime) -> dict[str, object]:
    upcoming = [b for b in store.demo_bookings() if datetime.fromisoformat(b.end_at) > now]
    upcoming.sort(key=lambda booking: datetime.fromisoformat(booking.start_at))
    return {
        "timezone": settings.timezone,
        "hours": {
            day: [start.strftime("%H:%M"), end.strftime("%H:%M")]
            for day, (start, end) in settings.hours.items()
        },
        "visits": [visit_json(b) for b in upcoming[:MAX_VISITS]],
    }
