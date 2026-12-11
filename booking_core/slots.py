"""Which times may be offered, and signed IDs for them. Pure functions: the caller
fetches the busy list and passes in the signing key."""

import base64
import hmac
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from booking_core.settings import Settings, VisitType

# Emergencies are only offered for today and tomorrow.
EMERGENCY_DAYS = 2
MIN_KEY_BYTES = 32
MAC_CHARS = 32  # 128 bits of SHA-256, short enough for the model to copy


@dataclass(frozen=True)
class Busy:
    staff_id: str | None  # None = no assigned user, so it blocks everyone
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime
    staff_id: str
    visit_type: VisitType


class BadSlot(ValueError):
    """Made up, altered, or offered to another lead."""


class SlotExpired(Exception):
    """A genuine token that is too old. Carries its slot for the duplicate check."""

    def __init__(self, slot: Slot) -> None:
        super().__init__("slot token expired")
        self.slot = slot


def is_idle(staff_id: str, start: datetime, end: datetime, busy: Sequence[Busy]) -> bool:
    """Touching is fine: a visit may start the minute another ends."""
    return not any(
        taken.staff_id in (None, staff_id) and taken.start < end and start < taken.end
        for taken in busy
    )


def leaves_emergency_cover(slot: Slot, busy: Sequence[Busy], settings: Settings) -> bool:
    """A routine visit must leave another tech idle for each emergency block it touches."""
    emergency_staff = settings.visit_types["emergency"].staff
    if slot.visit_type == "emergency":
        return True
    if settings.visit_types[slot.visit_type].staff != emergency_staff:
        return True
    others = [staff for staff in getattr(settings.staff, emergency_staff) if staff != slot.staff_id]
    day = slot.start.astimezone(settings.tz).date()
    return all(
        any(is_idle(staff, start, end, busy) for staff in others)
        for start, end in settings.emergency_windows(day)
        if start < slot.end and slot.start < end
    )


def is_free(slot: Slot, busy: Sequence[Busy], settings: Settings) -> bool:
    """Whether the slot may be booked. Needs the busy times of all staff, not only its own."""
    return is_idle(slot.staff_id, slot.start, slot.end, busy) and leaves_emergency_cover(
        slot, busy, settings
    )


def search_windows(
    today: date, visit_type: VisitType, settings: Settings
) -> Iterator[tuple[datetime, datetime]]:
    emergency = visit_type == "emergency"
    for offset in range(EMERGENCY_DAYS if emergency else settings.search_days):
        day = today + timedelta(days=offset)
        if emergency:
            yield from settings.emergency_windows(day)
        elif window := settings.working_window(day):
            yield window


def grid_starts(
    window: tuple[datetime, datetime], earliest: datetime, length: timedelta, grid: timedelta
) -> Iterator[datetime]:
    """Start times counted from the window's opening that still end inside it."""
    start, end = window
    while start + length <= end:
        if start >= earliest:
            yield start
        start += grid


def open_slots(
    now: datetime, visit_type: VisitType, busy: Sequence[Busy], settings: Settings
) -> list[Slot]:
    """Every bookable start time, in order, each with the first free person in settings."""
    rules = settings.visit_types[visit_type]
    length = timedelta(minutes=rules.minutes)
    grid = timedelta(minutes=settings.slot_grid_minutes)
    # Added in UTC: on a local time, the sum ignores a clock change.
    lead = timedelta(minutes=settings.min_lead_minutes)
    earliest = (now.astimezone(UTC) + lead).astimezone(settings.tz)
    staff_ids = getattr(settings.staff, rules.staff)

    found = []
    for window in search_windows(now.astimezone(settings.tz).date(), visit_type, settings):
        for start in grid_starts(window, earliest, length, grid):
            options = (Slot(start, start + length, staff, visit_type) for staff in staff_ids)
            if slot := next(
                (option for option in options if is_free(option, busy, settings)), None
            ):
                found.append(slot)
    return found


def spread_across_days(slots: Sequence[Slot], limit: int) -> list[Slot]:
    """The earliest slot of each day first, topped up with the earliest of the rest."""
    firsts: dict[date, Slot] = {}
    for slot in slots:
        firsts.setdefault(slot.start.date(), slot)
    rest = [slot for slot in slots if firsts[slot.start.date()] != slot]
    return sorted((list(firsts.values()) + rest)[:limit], key=lambda slot: slot.start)


def label(start: datetime) -> str:
    """"Tuesday, December 1 at 8:00 AM", in the start's own time zone."""
    hour = start.hour % 12 or 12  # strftime has no unpadded hour that works on Windows
    return f"{start:%A, %B} {start.day} at {hour}:{start:%M %p}"


def nearest(slots: Sequence[Slot], moment: datetime, limit: int) -> list[Slot]:
    """The slots closest to the moment, in time order."""
    closest = sorted(slots, key=lambda slot: abs(slot.start - moment))[:limit]
    return sorted(closest, key=lambda slot: slot.start)


def free_slots(
    now: datetime,
    visit_type: VisitType,
    busy: Sequence[Busy],
    settings: Settings,
    preferred: datetime | None = None,
    limit: int = 2,
) -> list[Slot]:
    """The slots to offer: the preferred time if free, else the nearest ones to it."""
    if any(moment and moment.utcoffset() is None for moment in (now, preferred)):
        raise ValueError("free_slots needs datetimes with a timezone")
    slots = open_slots(now, visit_type, busy, settings)
    if preferred is None:
        return spread_across_days(slots, limit)
    if exact := [slot for slot in slots if slot.start == preferred]:
        return exact
    return nearest(slots, preferred, limit)


def mac(body: bytes, key: bytes) -> bytes:
    # An unset key must never sign: anyone could then make up a slot.
    if len(key) < MIN_KEY_BYTES:
        raise ValueError(f"the slot signing key needs at least {MIN_KEY_BYTES} bytes")
    return hmac.new(key, body, "sha256").hexdigest()[:MAC_CHARS].encode()


def check_lead(lead_id: str) -> None:
    # A chat or call platform sends its own placeholder, "{{contact.id}}" or "{call_id}",
    # for every lead when a variable is not filled in.
    if not lead_id.strip() or "{" in lead_id or "}" in lead_id:
        raise BadSlot("not a lead id")  # the value is not echoed into logs


def sign(slot: Slot, lead_id: str, key: bytes, now: datetime, settings: Settings) -> str:
    """The slot ID the model passes back. Readable by anyone, changeable by no one."""
    check_lead(lead_id)
    expires = int(now.timestamp()) + settings.slot_token_ttl_minutes * 60
    fields = [slot.start.isoformat(), slot.end.isoformat(), slot.staff_id, slot.visit_type]
    body = base64.urlsafe_b64encode(json.dumps([*fields, lead_id, expires]).encode())
    return f"{body.decode()}.{mac(body, key).decode()}"


def verify(token: str, lead_id: str, key: bytes, now: datetime, settings: Settings) -> Slot:
    """The signed slot. Raises BadSlot, or SlotExpired once the token is too old."""
    check_lead(lead_id)
    # "replace" keeps odd model input from crashing; it then fails the signature.
    body, _, signature = token.encode(errors="replace").rpartition(b".")
    if not hmac.compare_digest(signature, mac(body, key)):
        raise BadSlot("slot signature does not match")
    # Decoded only now that the signature proves we wrote it.
    start, end, staff_id, visit_type, signed_lead, expires = json.loads(
        base64.urlsafe_b64decode(body)
    )
    if signed_lead != lead_id:
        raise BadSlot("slot was offered to another lead")
    start, end = (datetime.fromisoformat(t).astimezone(settings.tz) for t in (start, end))
    slot = Slot(start, end, staff_id, visit_type)
    if now.timestamp() >= expires:
        raise SlotExpired(slot)
    return slot
