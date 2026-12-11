import sqlite3
import time
from dataclasses import astuple, replace
from pathlib import Path

import pytest

from booking_core.redact import scrub
from booking_core.store import SCHEMA, Booking, CampaignContact, Store, Tokens

BOOKING = Booking(
    idempotency_key="key-1",
    lead_id="lead-A",
    jobber_client_id="client-1",
    kind="job",
    jobber_parent_id="job-1",
    jobber_item_id="visit-1",
    visit_type="repair",
    staff_id="tech-a",
    start_at="2026-12-01T15:00:00+00:00",
    end_at="2026-12-01T16:30:00+00:00",
)


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "app.db")


def test_a_booking_is_found_by_its_key_and_item_after_a_restart(tmp_path: Path) -> None:
    Store(tmp_path / "app.db").save_booking(BOOKING)
    reopened = Store(tmp_path / "app.db")

    assert reopened.booking_by_key("key-1") == BOOKING
    assert reopened.booking_by_item("visit-1") == BOOKING
    assert reopened.booking_by_key("key-2") is None


def test_a_demo_1_database_gains_the_new_columns_and_keeps_its_rows(tmp_path: Path) -> None:
    old = sqlite3.connect(tmp_path / "app.db")
    old.executescript(SCHEMA)  # the tables as Demo 1 left them
    old.execute(
        "INSERT INTO bookings (idempotency_key, lead_id, jobber_client_id, kind,"
        " jobber_parent_id, jobber_item_id, visit_type, staff_id, start_at, end_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        astuple(BOOKING)[:10],
    )
    old.commit()
    old.close()

    Store(tmp_path / "app.db")
    store = Store(tmp_path / "app.db")  # a second start changes nothing

    assert store.booking_by_key("key-1") == BOOKING  # source "lead", no quote
    assert (BOOKING.summary, BOOKING.caller, BOOKING.moves) == ("", "", 0)
    columns = {row["name"] for row in store.db.execute("PRAGMA table_info(bookings)")}
    assert {"summary", "property_id", "moved_from", "moves", "caller"} <= columns


def test_a_quote_id_is_not_mistaken_for_a_phone_number(store: Store) -> None:
    store.audit("get_quote", "lead-A", {"quote_id": "quote-12345678"}, ok=True)

    assert "quote-12345678" in audit_text(store)


def test_one_key_can_never_hold_two_bookings(store: Store) -> None:
    store.save_booking(BOOKING)

    with pytest.raises(sqlite3.IntegrityError):
        store.save_booking(BOOKING)


def test_a_reset_forgets_the_campaign_so_the_lists_can_queue_everyone_again(store: Store) -> None:
    row = CampaignContact("contact-1", "client-A", "quote-A", "stale_quote", 9000.0, "2026-12-01")
    store.save_campaign(row)
    store.log_skip("client-B", "do not contact", "2026-12-01")
    store.save_tokens(Tokens("access", "refresh", 1))

    store.clear_demo()

    assert store.campaign("client-A", "contact-1") == []
    assert store.db.execute("SELECT COUNT(*) FROM skip_log").fetchone()[0] == 0
    assert store.tokens() is not None


def test_saving_tokens_replaces_the_old_pair(store: Store) -> None:
    assert store.tokens() is None
    store.save_tokens(Tokens("access-1", "refresh-1", 100))
    store.save_tokens(Tokens("access-2", "refresh-2", 200))

    assert store.tokens() == Tokens("access-2", "refresh-2", 200)


def audit_text(store: Store) -> str:
    return str(store.audit_rows())


@pytest.mark.parametrize(
    "phone",
    ["(212) 555-0147", "212.555.0147", "+12125550147", "212 555 0147", "1-212-555-0147", "5550147"],
)
def test_no_audit_row_holds_a_full_phone_number(store: Store, phone: str) -> None:
    store.audit(
        "find_or_create_client",
        "lead-A",
        {"phone": phone, "issue_summary": f"AC out, call {phone} please"},
        ok=False,
        error=f"bad {phone}",
        decision=f"no client for {phone}",
    )

    text = audit_text(store)
    assert phone not in text
    assert "5550147" not in "".join(filter(str.isdigit, text))
    assert "0147" in text


@pytest.mark.parametrize(
    "street",
    ["12 West 34th Street", "350 5th Ave", "7 Elm Rd.", "99 Broadway", "42 Elmwood"],
)
def test_no_audit_row_holds_a_street(store: Store, street: str) -> None:
    store.audit(
        "find_or_create_client",
        "lead-A",
        {"street": street, "zip": "10001", "issue_summary": f"No heat at {street.upper()}, help"},
        ok=True,
        decision=f"added property {street}",
    )

    text = audit_text(store).casefold()
    assert street.casefold().rstrip(".") not in text
    assert "10001" in text


@pytest.mark.parametrize("street", ["12 West 34th Street", "350 5th Ave", "99 Broadway"])
def test_a_street_typed_only_into_free_text_is_removed(store: Store, street: str) -> None:
    store.audit("book_visit", "lead-A", {"issue_summary": f"Leak at {street} again"}, ok=True)

    text = audit_text(store)
    assert street not in text
    assert "again" in text


def test_an_email_keeps_only_its_domain(store: Store) -> None:
    store.audit("find_or_create_client", "lead-A", {"email": "pat.lee@example.com"}, ok=True)

    assert "pat.lee" not in audit_text(store)
    assert "example.com" in audit_text(store)


def test_ids_dates_and_zips_stay_readable(store: Store) -> None:
    args = {
        "client_id": "Q2xpZW50LzEyMzQ1Njc4",
        "preferred_start": "2026-12-01T10:00:00-05:00",
        "zip": "10001-1234",
        "visit_type": "repair",
    }

    store.audit("find_open_times", "1234567abc", args, ok=True, decision="offered 2026-12-01")

    row = store.audit_rows()[0]
    assert row["lead_id"] == "1234567abc"
    assert "Q2xpZW50LzEyMzQ1Njc4" in row["args_redacted"]
    assert "2026-12-01T10:00:00-05:00" in row["args_redacted"]
    assert '"10001"' in row["args_redacted"]
    assert row["decision"] == "offered 2026-12-01"


def test_long_text_is_cut_after_it_is_scrubbed(store: Store) -> None:
    summary = "x" * 195 + " 212-555-0147 " + "y" * 100

    store.audit("book_visit", "lead-A", {"issue_summary": summary}, ok=True)

    args = store.audit_rows()[0]["args_redacted"]
    assert "555" not in args
    assert "y" * 10 not in args


def test_the_newest_audit_rows_come_first(store: Store) -> None:
    for tool in ("first", "second", "third"):
        store.audit(tool, "lead-A", {}, ok=True)

    assert [row["tool"] for row in store.audit_rows(limit=2)] == ["third", "second"]


@pytest.mark.parametrize(
    "phone",
    [
        "212_555_0147",
        "212,555,0147",
        "212–555–0147",
        "212‑555‑0147",
        "212•555•0147",
    ],
)
def test_odd_separators_do_not_get_a_phone_into_the_log(store: Store, phone: str) -> None:
    store.audit("x", "lead-A", {"phone": phone, "issue_summary": f"call {phone}"}, ok=False)

    assert "555" not in str(store.audit_rows()[0]["args_redacted"])


def test_the_phone_field_is_masked_however_it_is_written(store: Store) -> None:
    store.audit("x", "lead-A", {"phone": "212 then 555 then 0147"}, ok=False)

    assert '"***0147"' in store.audit_rows()[0]["args_redacted"]


@pytest.mark.parametrize(
    "street",
    [
        "1 Rockefeller Plaza",
        "12 Maple Trail",
        "8 Spruce Walk",
        "12 Dr. Martin Luther King Junior Memorial Blvd",
    ],
)
def test_longer_and_rarer_street_names_are_removed(store: Store, street: str) -> None:
    store.audit("x", "lead-A", {"issue_summary": f"Leak at {street} today"}, ok=True)

    text = str(store.audit_rows()[0]["args_redacted"])
    assert not set(street.split()[1:]) & set(text.replace('"', " ").split())


def test_a_known_street_is_removed_whatever_its_spacing(store: Store) -> None:
    args = {"street": "42  Elmwood"}

    store.audit("x", "lead-A", args, ok=False, decision="no property at 42 Elmwood")

    assert "Elmwood" not in str(store.audit_rows()[0])


def test_a_huge_argument_is_scrubbed_quickly() -> None:
    started = time.monotonic()

    scrub("a" * 100_000)

    assert time.monotonic() - started < 2


def test_claim_reply_only_once(store: Store) -> None:
    assert store.claim_reply("m1", "2026-12-08T10:00:00Z") is True
    assert store.claim_reply("m1", "2026-12-08T10:00:05Z") is False
    assert store.replied("m1") is True
    assert store.replied("m2") is False


def test_only_bookings_older_than_the_cutoff_are_listed(store: Store) -> None:
    newer = replace(BOOKING, idempotency_key="k-new", jobber_item_id="visit-new")
    store.save_booking(replace(BOOKING, idempotency_key="k-old"))
    store.save_booking(newer)
    with store.db:
        store.db.execute(
            "UPDATE bookings SET created_at = '2026-12-01 10:00:00' WHERE idempotency_key = 'k-old'"
        )

    old = store.bookings_made_before("2026-12-02 00:00:00")

    assert [b.idempotency_key for b in old] == ["k-old"]
    store.forget_bookings(["k-old"])
    assert store.bookings_made_before("2099-01-01 00:00:00") == [newer]




def test_moving_a_booking_keeps_its_key_and_queues_the_old_parent(store: Store) -> None:
    store.save_booking(BOOKING)

    moved = store.move_booking(
        "key-1", "job-2", "visit-2", "tech-b", "2026-12-02T15:00:00+00:00",
        "2026-12-02T16:30:00+00:00", "job",
    )  # fmt: skip

    assert store.booking_by_key("key-1") == moved
    assert (moved.jobber_parent_id, moved.jobber_item_id, moved.staff_id) == (
        "job-2", "visit-2", "tech-b",
    )  # fmt: skip
    assert moved.start_at == "2026-12-02T15:00:00+00:00"
    assert moved.moved_from == BOOKING.start_at
    assert moved.moves == 1
    assert store.stale_items() == [("job-1", "job")]


def test_only_this_callers_upcoming_booking_is_found_to_move(store: Store) -> None:
    def add(key: str, **changes: object) -> None:
        store.save_booking(
            replace(BOOKING, idempotency_key=key, jobber_item_id=key, **changes)  # type: ignore[arg-type]
        )

    now = "2026-11-30T00:00:00+00:00"
    add("other", caller="h2", lead_id="call-9")
    add("past", caller="h1", start_at="2026-11-01T15:00:00+00:00")
    add("tune", caller="h1", visit_type="tune_up")
    add("unknown-other-lead", caller="", lead_id="call-9")
    assert store.booking_to_move("call-1", "h1", "repair", now) is None

    add("same-lead", caller="", lead_id="call-1")
    found = store.booking_to_move("call-1", "h1", "repair", now)
    assert found is not None and found.idempotency_key == "same-lead"

    add("mine-old", caller="h1")
    add("mine-new", caller="h1")
    found = store.booking_to_move("call-2", "h1", "repair", now)
    assert found is not None and found.idempotency_key == "mine-new"
    # An unknown number never matches the blank hash of other rows.
    found = store.booking_to_move("call-1", "", "repair", now)
    assert found is not None and found.idempotency_key == "same-lead"
