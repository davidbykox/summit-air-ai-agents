"""Offering times and booking them. Every rule is checked again here, whatever the model says."""

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal, Protocol, get_args

from booking_core.area import normalize_zip
from booking_core.clients import Property
from booking_core.jobber import JobberError
from booking_core.lookup import Upcoming
from booking_core.quotes import QuoteBook, lead_quote
from booking_core.redact import scrub
from booking_core.results import Outcome, audited, fail, ok
from booking_core.safety import find_hazard
from booking_core.settings import Settings, VisitType
from booking_core.slots import (
    EMERGENCY_DAYS,
    BadSlot,
    Busy,
    Slot,
    SlotExpired,
    check_lead,
    free_slots,
    is_free,
    label,
    nearest,
    open_slots,
    sign,
    verify,
)
from booking_core.store import Attempt, Booking, Store

log = logging.getLogger("summit")
Kind = Literal["job", "assessment"]
# Starts the notes of every visit made here, so a retry can recognise its own.
BOOKED_MARK = "Booked by AI assistant"
# What the reply calls the two Jobber ids.
ID_NAMES = {"job": ("job_id", "visit_id"), "assessment": ("request_id", "assessment_id")}


@dataclass(frozen=True)
class NewVisit:
    client_id: str
    property_id: str
    slot: Slot
    notes: str


@dataclass(frozen=True)
class Visit:
    parent_id: str  # job or request
    item_id: str  # visit or assessment
    staff_id: str
    start: datetime
    end: datetime


class VisitMismatch(JobberError):
    """Jobber made a visit, but not the one asked for. Someone has to look."""


class Schedule(Protocol):
    """Jobber's calendar. Failures raise jobber.JobberError."""

    async def busy(self, start: datetime, end: datetime) -> Sequence[Busy]:
        """Every visit and assessment of all staff that overlaps the range."""
        ...

    async def get_property(self, property_id: str) -> Property | None: ...

    async def find_visit(self, property_id: str, start: datetime, kind: Kind) -> Visit | None:
        """A visit this assistant already made for the property at that start."""
        ...

    async def upcoming(
        self, property_ids: Sequence[str], start: datetime, end: datetime
    ) -> Sequence[Upcoming]:
        """The visits and assessments at those properties that start in the range."""
        ...

    async def create(self, kind: Kind, request: NewVisit) -> Visit:
        """Raises VisitMismatch if the person or time differ from the request."""
        ...

    async def remove(self, kind: Kind, parent_id: str) -> None:
        """Closes a job or archives a request, taking its visit off the calendar."""
        ...


def booking_key(lead_id: str, slot: Slot, quote_id: str = "") -> str:
    """The same lead, start, person, visit type and quote is the same booking, whatever the
    token."""
    parts = [lead_id, slot.start.astimezone(UTC).isoformat(), slot.staff_id, slot.visit_type]
    parts += [quote_id] if quote_id else []
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


class Bookings:
    """One per server process: its locks are what stop double bookings."""

    def __init__(
        self,
        schedule: Schedule,
        store: Store,
        settings: Settings,
        key: bytes,
        clock: Callable[[], datetime] | None = None,
        search_from: Callable[[], datetime | None] = lambda: None,
        quotes: QuoteBook | None = None,  # needed only for reconfirm visits
    ) -> None:
        self.schedule = schedule
        self.store = store
        self.settings = settings
        self.key = key
        self.clock = clock or settings.local_now
        self.search_from = search_from  # offers start no earlier than this
        self.quotes = quotes
        # Per staff group, not per person: the emergency-cover rule spans all techs.
        self.locks = {"techs": asyncio.Lock(), "advisor": asyncio.Lock()}

    async def find_open_times(
        self, lead_id: str, visit_type: str, zip_text: str, preferred_start: str | None = None
    ) -> dict[str, object]:
        args = {"visit_type": visit_type, "zip": zip_text, "preferred_start": preferred_start}
        work = self.offer(lead_id, visit_type, zip_text, preferred_start)
        return await audited(self.store, "find_open_times", lead_id, args, work)

    async def book_visit(
        self, lead_id: str, client_id: str, property_id: str, slot_id: str, issue_summary: str
    ) -> dict[str, object]:
        return await self.audited_book(
            "job", lead_id, client_id, property_id, slot_id, issue_summary
        )

    async def book_estimate(
        self, lead_id: str, client_id: str, property_id: str, slot_id: str, issue_summary: str
    ) -> dict[str, object]:
        return await self.audited_book(
            "assessment", lead_id, client_id, property_id, slot_id, issue_summary
        )

    async def book_reconfirm_visit(
        self,
        lead_id: str,
        client_id: str,
        property_id: str,
        slot_id: str,
        quote_id: str,
        issue_summary: str,
    ) -> dict[str, object]:
        args = {
            "client_id": client_id,
            "property_id": property_id,
            "slot_id": slot_id,
            "quote_id": quote_id,
            "issue_summary": issue_summary,
        }
        work = self.book(
            "assessment", lead_id, client_id, property_id, slot_id, issue_summary, args, quote_id
        )
        return await audited(self.store, "book_reconfirm_visit", lead_id, args, work)

    async def audited_book(
        self,
        kind: Kind,
        lead_id: str,
        client_id: str,
        property_id: str,
        slot_id: str,
        issue_summary: str,
    ) -> dict[str, object]:
        tool = "book_visit" if kind == "job" else "book_estimate"
        args = {
            "client_id": client_id,
            "property_id": property_id,
            "slot_id": slot_id,
            "issue_summary": issue_summary,
        }
        work = self.book(kind, lead_id, client_id, property_id, slot_id, issue_summary, args)
        return await audited(self.store, tool, lead_id, args, work)

    async def reschedule_visit(self, lead_id: str, slot_id: str) -> dict[str, object]:
        work = self.move(lead_id, slot_id)
        return await audited(self.store, "reschedule_visit", lead_id, {"slot_id": slot_id}, work)

    async def cancel_visit(self, lead_id: str, visit_type: str) -> dict[str, object]:
        work = self.cancel(lead_id, visit_type)
        return await audited(self.store, "cancel_visit", lead_id, {"visit_type": visit_type}, work)

    def search_start(self, now: datetime) -> datetime:
        floor = self.search_from()
        return max(now, floor) if floor else now

    def search_range(self, now: datetime, *extra_days: date) -> tuple[datetime, datetime]:
        """Whole local days, so a whole emergency block is always inside."""
        today = now.astimezone(self.settings.tz).date()
        last = today + timedelta(days=max(self.settings.search_days, EMERGENCY_DAYS) - 1)
        first, last = min([today, *extra_days]), max([last, *extra_days])
        midnight = time(tzinfo=self.settings.tz)
        return (
            datetime.combine(first, midnight),
            datetime.combine(last + timedelta(days=1), midnight),
        )

    def offers(self, slots: Sequence[Slot], lead_id: str, now: datetime) -> list[dict[str, str]]:
        return [
            {
                "slot_id": sign(slot, lead_id, self.key, now, self.settings),
                "label": label(slot.start),
                # With the year, which the label lacks: what preferred_start is built from.
                "start": f"{slot.start.astimezone(self.settings.tz):%Y-%m-%dT%H:%M}",
            }
            for slot in slots
        ]

    async def offer(
        self, lead_id: str, visit_type: str, zip_text: str, preferred_start: str | None
    ) -> Outcome:
        try:
            check_lead(lead_id)
            preferred = datetime.fromisoformat(preferred_start) if preferred_start else None
        except ValueError:  # BadSlot is one too
            return fail("BAD_INPUT", "unreadable lead id or preferred time")
        if visit_type not in get_args(VisitType):
            return fail("BAD_INPUT", "unknown visit type")
        if not (zip_code := normalize_zip(zip_text)):
            return fail("BAD_INPUT", "unreadable ZIP")
        if zip_code not in self.settings.service_zips:
            return fail("OUT_OF_AREA", f"ZIP {zip_code} is not served")
        if preferred and preferred.utcoffset() is None:
            preferred = preferred.replace(tzinfo=self.settings.tz)

        now = self.clock()
        start = self.search_start(now)
        busy = await self.schedule.busy(*self.search_range(start))
        slots = free_slots(start, visit_type, busy, self.settings, preferred)
        if not slots:
            return fail("NO_SLOTS", f"no free {visit_type} time in the search window")
        offered = self.offers(slots, lead_id, now)
        times = ", ".join(offer["label"] for offer in offered)
        return ok(f"offered {visit_type}: {times}", slots=offered)

    async def book(
        self,
        kind: Kind,
        lead_id: str,
        client_id: str,
        property_id: str,
        slot_id: str,
        issue_summary: str,
        audit_args: dict[str, str],
        quote_id: str | None = None,  # set by book_reconfirm_visit alone
    ) -> Outcome:
        # Safety first: nothing else about a gas or CO message matters.
        if term := find_hazard(issue_summary, self.settings.hazard_terms):
            return fail(
                "SAFETY_BLOCK",
                f"blocked: the issue mentions {term!r}",
                safety_message=self.settings.safety_message,
            )
        if not issue_summary.strip():
            return fail("BAD_INPUT", "no issue summary")
        now = self.clock()
        try:
            slot, expired = verify(slot_id, lead_id, self.key, now, self.settings), False
        except SlotExpired as error:
            slot, expired = error.slot, True  # it may already be booked: look before refusing
        except BadSlot as error:
            return fail("BAD_INPUT", str(error))
        if (slot.visit_type == "reconfirm") != (quote_id is not None):
            return fail("BAD_INPUT", "reconfirm slots and quotes are for book_reconfirm_visit")
        rules = self.settings.visit_types[slot.visit_type]
        if rules.jobber != kind:
            return fail("BAD_INPUT", f"a {slot.visit_type} slot cannot be booked as a {kind}")

        async with self.locks[rules.staff]:
            quote, wanted = None, quote_id or ""
            if quote_id is not None:
                # Read on every call: it may have been approved since the offer.
                quote = await lead_quote(self.quotes, self.store, lead_id, quote_id)
                if quote is None or quote.client_id != client_id:
                    return fail("BAD_INPUT", "the quote does not belong to this client")
                wanted = quote.quote.id  # Jobber accepts more than one spelling
                if booked := self.store.booking_by_quote(wanted):
                    return self.confirmed(booked, "this quote already has its visit")
            key = booking_key(lead_id, slot, wanted)
            if booked := self.store.booking_by_key(key):
                return self.confirmed(booked, "already booked")
            # Another create could add another wrong visit.
            if reason := self.store.flag_reason(lead_id, kind):
                return fail("UPSTREAM_DOWN", reason)

            home = await self.schedule.get_property(property_id)
            if home is None or home.client_id != client_id:
                return fail("BAD_INPUT", "the property does not belong to this client")
            audit_args["street"] = home.street  # so the log can strip it from the summary
            summary = scrub(issue_summary.strip(), (home.street,))  # what the board may show
            if normalize_zip(home.zip_code) not in self.settings.service_zips:
                return fail("OUT_OF_AREA", f"the property's ZIP {home.zip_code} is not served")

            # An earlier create may have worked although its reply was lost, even if
            # the model now asks for another time.
            if earlier := self.store.attempt(lead_id, kind):
                start = datetime.fromisoformat(earlier.start_at)
                if visit := await self.schedule.find_visit(earlier.property_id, start, kind):
                    if problem := self.unfit(visit, earlier.visit_type):
                        return fail("UPSTREAM_DOWN", problem)
                    booked = self.store.booking_by_item(visit.item_id) or self.record(
                        earlier.idempotency_key,
                        lead_id,
                        client_id,
                        kind,
                        earlier.visit_type,
                        visit,
                        earlier.quote_id,
                        summary,
                        earlier.property_id,
                    )
                    self.store.clear_attempt(lead_id, kind)
                    # Another quote's visit is now recorded, but answers nothing here.
                    if booked.quote_id == wanted:
                        return self.confirmed(booked, "an earlier attempt had already booked this")

            # The same, for a visit this server has no note of.
            if visit := await self.schedule.find_visit(property_id, slot.start, kind):
                known = self.store.booking_by_item(visit.item_id)
                if known is None or known.quote_id == wanted:
                    if problem := self.unfit(visit, slot.visit_type):
                        return fail("UPSTREAM_DOWN", problem)
                    booked = known or self.record(
                        key,
                        lead_id,
                        client_id,
                        kind,
                        slot.visit_type,
                        visit,
                        wanted,
                        summary,
                        property_id,
                    )
                    return self.confirmed(booked, "found the visit already in Jobber")

            if quote and not quote.is_open:
                return fail("QUOTE_CLOSED", f"quote #{quote.number} is {quote.quote.status}")
            if expired or slot.start <= now:
                return fail("SLOT_EXPIRED", f"the offer of {label(slot.start)} is too old")
            day = slot.start.astimezone(self.settings.tz).date()
            start = self.search_start(now)
            busy = await self.schedule.busy(*self.search_range(start, day))
            if not is_free(slot, busy, self.settings):
                open_now = open_slots(start, slot.visit_type, busy, self.settings)
                others = nearest(open_now, slot.start, 2)
                return fail(
                    "SLOT_TAKEN",
                    f"{label(slot.start)} was taken after it was offered",
                    alternatives=self.offers(others, lead_id, now),
                )
            # Jobber cannot attach a request to an existing quote, so the visit names it.
            about = f" Reconfirm quote #{quote.number}." if quote else ""
            notes = f"{BOOKED_MARK}.{about} Issue: {issue_summary.strip()}"
            start_at = slot.start.astimezone(UTC).isoformat()
            self.store.save_attempt(
                Attempt(lead_id, kind, property_id, start_at, slot.visit_type, key, wanted)
            )
            try:
                visit = await self.schedule.create(
                    kind, NewVisit(client_id, property_id, slot, notes)
                )
            except VisitMismatch as error:
                self.store.flag(lead_id, kind, str(error))
                raise
            booked = self.record(
                key, lead_id, client_id, kind, slot.visit_type, visit, wanted, summary, property_id
            )
            self.store.clear_attempt(lead_id, kind)
        return self.confirmed(booked, "booked")

    async def move(self, lead_id: str, slot_id: str) -> Outcome:
        """Moves the caller's newest upcoming visit of the slot's type to the slot. The new
        visit is made before the old one is removed, so a failure never leaves none."""
        now = self.clock()
        try:
            slot, expired = verify(slot_id, lead_id, self.key, now, self.settings), False
        except SlotExpired as error:
            slot, expired = error.slot, True  # a retry of a move that already happened
        except BadSlot as error:
            return fail("BAD_INPUT", str(error))
        if slot.visit_type == "reconfirm":
            return fail("BAD_INPUT", "reconfirm visits cannot be moved")
        rules = self.settings.visit_types[slot.visit_type]
        kind: Kind = rules.jobber
        new_start = slot.start.astimezone(UTC).isoformat()

        async with self.locks[rules.staff]:
            after = now.astimezone(UTC).replace(microsecond=0).isoformat()
            caller = self.store.caller_of(lead_id)
            row = self.store.booking_to_move(lead_id, caller, slot.visit_type, after)
            if row is None:
                return fail("CANNOT_MOVE", f"no upcoming {slot.visit_type} visit for this caller")
            old_start = datetime.fromisoformat(row.start_at)
            was = label(old_start.astimezone(self.settings.tz))
            if self.store.flag_reason(row.lead_id, kind) or self.store.flag_reason(lead_id, kind):
                return fail("UPSTREAM_DOWN", "a visit for this caller needs checking first")
            if (row.start_at, row.staff_id) == (new_start, slot.staff_id):
                left = row.moved_from or row.start_at
                was_then = label(datetime.fromisoformat(left).astimezone(self.settings.tz))
                return self.confirmed(row, "already moved", was=was_then)
            if pending := self.store.pending_move(row.idempotency_key):
                start = datetime.fromisoformat(pending[0])
                if visit := await self.schedule.find_visit(row.property_id, start, kind):
                    if problem := self.unfit(visit, row.visit_type):
                        return fail("UPSTREAM_DOWN", problem)
                    return await self.finish_move(row, visit, kind, was)
                self.store.clear_move(row.idempotency_key)  # that create never happened
            soon = now + timedelta(minutes=self.settings.min_lead_minutes)
            if (
                not row.property_id
                or row.moves >= self.settings.voice_limits.moves_per_booking
                or old_start <= soon
            ):
                return fail("CANNOT_MOVE", "this visit cannot be changed any more")
            if expired or slot.start <= now:
                return fail("SLOT_EXPIRED", f"the offer of {label(slot.start)} is too old")

            day = slot.start.astimezone(self.settings.tz).date()
            start = self.search_start(now)
            busy = list(await self.schedule.busy(*self.search_range(start, day)))
            leaving = Busy(row.staff_id, old_start, datetime.fromisoformat(row.end_at))
            if leaving in busy:
                busy.remove(leaving)  # the time being left is free for the new visit
            if not is_free(slot, busy, self.settings):
                others = nearest(open_slots(start, slot.visit_type, busy, self.settings), slot.start, 2)
                return fail(
                    "SLOT_TAKEN",
                    f"{label(slot.start)} was taken after it was offered",
                    alternatives=self.offers(others, lead_id, now),
                )

            self.store.save_move(row.idempotency_key, new_start, slot.staff_id)
            notes = f"{BOOKED_MARK}. Moved from {was}. Issue: {row.summary}"
            try:
                visit = await self.schedule.create(
                    kind, NewVisit(row.jobber_client_id, row.property_id, slot, notes)
                )
            except VisitMismatch as error:
                self.store.flag(row.lead_id, kind, str(error))
                raise
            return await self.finish_move(row, visit, kind, was)

    async def cancel(self, lead_id: str, visit_type: str) -> Outcome:
        """Cancels the caller's newest upcoming visit of this type, chosen as a move would.
        Jobber first: a failed removal leaves the row as it was."""
        rules = self.settings.visit_types.get(visit_type)
        if rules is None or visit_type == "reconfirm":
            return fail("BAD_INPUT", "unknown visit type")
        async with self.locks[rules.staff]:
            now = self.clock()
            after = now.astimezone(UTC).replace(microsecond=0).isoformat()
            caller = self.store.caller_of(lead_id)
            row = self.store.booking_to_move(lead_id, caller, visit_type, after)
            if row is None:
                return fail("CANNOT_CANCEL", f"no upcoming {visit_type} visit for this caller")
            start = datetime.fromisoformat(row.start_at)
            soon = now + timedelta(minutes=self.settings.min_lead_minutes)
            if start <= soon:
                return fail("CANNOT_CANCEL", "this visit cannot be changed any more")
            try:
                await self.schedule.remove(row.kind, row.jobber_parent_id)
            except JobberError as error:
                log.warning("%s %s not cancelled: %s", row.kind, row.jobber_parent_id, error)
                return fail("UPSTREAM_DOWN", "Jobber did not cancel the visit")
            self.store.cancel_booking(row.idempotency_key)
            self.store.forget_stale(row.jobber_parent_id)
            return ok("cancelled", label=label(start.astimezone(self.settings.tz)))

    async def finish_move(self, row: Booking, visit: Visit, kind: Kind, was: str) -> Outcome:
        moved = self.store.move_booking(
            row.idempotency_key,
            visit.parent_id,
            visit.item_id,
            visit.staff_id,
            visit.start.astimezone(UTC).isoformat(),
            visit.end.astimezone(UTC).isoformat(),
            kind,
        )
        self.store.clear_move(row.idempotency_key)
        try:
            await self.schedule.remove(kind, row.jobber_parent_id)
            self.store.forget_stale(row.jobber_parent_id)
        except JobberError as error:
            # Still queued: the hourly clear run removes it.
            log.warning("old %s %s not removed yet: %s", kind, row.jobber_parent_id, error)
        return self.confirmed(moved, "moved", was=was)

    def unfit(self, visit: Visit, visit_type: str) -> str | None:
        """Why a visit found in Jobber cannot be confirmed to the lead, if it cannot."""
        length = timedelta(minutes=self.settings.visit_types[visit_type].minutes)
        if visit.staff_id and visit.end - visit.start == length:
            return None
        return f"{visit.item_id} in Jobber lacks its person or full length: check it"

    def record(
        self,
        key: str,
        lead_id: str,
        client_id: str,
        kind: Kind,
        visit_type: str,
        visit: Visit,
        quote_id: str,
        summary: str = "",
        property_id: str = "",
    ) -> Booking:
        booking = Booking(
            idempotency_key=key,
            lead_id=lead_id,
            jobber_client_id=client_id,
            kind=kind,
            jobber_parent_id=visit.parent_id,
            jobber_item_id=visit.item_id,
            visit_type=visit_type,
            staff_id=visit.staff_id,
            start_at=visit.start.astimezone(UTC).isoformat(),
            end_at=visit.end.astimezone(UTC).isoformat(),
            source="reactivation" if self.store.lead_clients(lead_id) else "lead",
            quote_id=quote_id,
            summary=summary,
            property_id=property_id,
            caller=self.store.caller_of(lead_id),  # '' on GHL and other lines
        )
        self.store.save_booking(booking)
        return booking

    def confirmed(self, booking: Booking, how: str, **extra: object) -> Outcome:
        parent, item = ID_NAMES[booking.kind]
        start = datetime.fromisoformat(booking.start_at).astimezone(self.settings.tz)
        return ok(
            f"{how}: {booking.visit_type} {label(start)} with {booking.staff_id}",
            **{parent: booking.jobber_parent_id, item: booking.jobber_item_id},
            start=start.isoformat(),
            label=label(start),
            **extra,
        )
