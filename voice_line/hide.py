"""Blanks the issue line of one visit on the public page.

On Fly: MSYS_NO_PATHCONV=1 fly ssh console -C "python -m voice_line.hide <feed id>" """

import os
import sys

from booking_core.store import Store
from voice_line.feed import feed_id


def hide(store: Store, wanted: str) -> bool:
    for booking in store.demo_bookings():
        if feed_id(booking.idempotency_key) == wanted:
            store.hide_summary(booking.idempotency_key)
            return True
    return False


if __name__ == "__main__":
    found = hide(Store(os.environ.get("DB_PATH") or "app.db"), sys.argv[1])
    print("hidden" if found else "no visit with that id")
    sys.exit(0 if found else 1)
