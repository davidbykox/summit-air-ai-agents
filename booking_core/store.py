"""SQLite: Jobber tokens, bookings, the audit log and Demo 2's campaign.

Audit text is redacted here, so no caller can forget to do it."""

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import asdict, astuple, dataclass, fields
from datetime import date
from pathlib import Path

from booking_core.redact import known_streets, redact_args, redact_value, scrub

SCHEMA = """
CREATE TABLE IF NOT EXISTS oauth_tokens (
  provider TEXT PRIMARY KEY, access_token TEXT, refresh_token TEXT, expires_at INTEGER);

CREATE TABLE IF NOT EXISTS bookings (
  id INTEGER PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL,
  lead_id TEXT, ghl_contact_id TEXT, jobber_client_id TEXT,
  kind TEXT CHECK (kind IN ('job','assessment')),
  jobber_parent_id TEXT, jobber_item_id TEXT,
  visit_type TEXT, staff_id TEXT, start_at TEXT, end_at TEXT,
  demo INTEGER DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP);

-- A create sent to Jobber and not yet confirmed.
CREATE TABLE IF NOT EXISTS pending_bookings (
  lead_id TEXT, kind TEXT, property_id TEXT, start_at TEXT, visit_type TEXT,
  idempotency_key TEXT, PRIMARY KEY (lead_id, kind));

-- Jobber made something other than asked: no more creates until someone has looked.
CREATE TABLE IF NOT EXISTS flagged_bookings (
  lead_id TEXT, kind TEXT, reason TEXT, PRIMARY KEY (lead_id, kind));

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP,
  tool TEXT, lead_id TEXT, args_redacted TEXT, ok INTEGER,
  error TEXT, decision TEXT, ms INTEGER);

-- Demo 2: who was queued. quote_id is '' for a past customer, as NULLs never collide.
CREATE TABLE IF NOT EXISTS campaign_contacts (
  id INTEGER PRIMARY KEY, ghl_contact_id TEXT NOT NULL, jobber_client_id TEXT NOT NULL,
  quote_id TEXT NOT NULL DEFAULT '', list TEXT NOT NULL, value REAL NOT NULL,
  queued_at TEXT NOT NULL, released_at TEXT, outcome TEXT, lost_reason TEXT,
  UNIQUE (jobber_client_id, quote_id));

CREATE TABLE IF NOT EXISTS skip_log (
  id INTEGER PRIMARY KEY, jobber_client_id TEXT NOT NULL, rule TEXT NOT NULL, at TEXT NOT NULL);

-- The n8n edition: customer messages already answered, so one gets one reply.
CREATE TABLE IF NOT EXISTS n8n_replies (message_id TEXT PRIMARY KEY, at TEXT NOT NULL);

-- The phone line: calls let in, by a keyed hash of the caller's number ('' = hidden number).
CREATE TABLE IF NOT EXISTS inbound_calls (
  id INTEGER PRIMARY KEY, who TEXT NOT NULL, at TEXT NOT NULL);

-- A move started and not yet confirmed, so a lost reply can be found again.
CREATE TABLE IF NOT EXISTS pending_moves (
  idempotency_key TEXT PRIMARY KEY, start_at TEXT NOT NULL, staff_id TEXT NOT NULL);

-- Jobber parents a move replaced and could not remove yet; the clear run removes them.
CREATE TABLE IF NOT EXISTS stale_items (parent_id TEXT PRIMARY KEY, kind TEXT NOT NULL);

-- Which caller (keyed hash, '' = hidden number) each call came from, for a short while.
CREATE TABLE IF NOT EXISTS call_callers (
  call_id TEXT PRIMARY KEY, who TEXT NOT NULL, at TEXT NOT NULL);

-- Which client's demo line each call rang, for a short while (clients/<slug>.yaml).
CREATE TABLE IF NOT EXISTS call_clients (
  call_id TEXT PRIMARY KEY, slug TEXT NOT NULL, at TEXT NOT NULL);
"""
# Columns added since Demo 1's database was made. Append only: never edit a line.
ADDED_COLUMNS = (
    ("bookings", "source", "TEXT NOT NULL DEFAULT 'lead'"),  # or "reactivation"
    ("bookings", "quote_id", "TEXT NOT NULL DEFAULT ''"),  # of a reconfirm visit
    ("pending_bookings", "quote_id", "TEXT NOT NULL DEFAULT ''"),
    ("bookings", "summary", "TEXT NOT NULL DEFAULT ''"),  # scrubbed issue, for the public board
    ("bookings", "property_id", "TEXT NOT NULL DEFAULT ''"),
    ("bookings", "moved_from", "TEXT NOT NULL DEFAULT ''"),  # UTC start before the last move
    ("bookings", "moves", "INTEGER NOT NULL DEFAULT 0"),
    ("bookings", "caller", "TEXT NOT NULL DEFAULT ''"),  # keyed hash of the number; '' = unknown
    ("bookings", "cancelled", "INTEGER NOT NULL DEFAULT 0"),  # 1 = the caller cancelled it
)
PROVIDER = "jobber"


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_at: int  # Unix seconds


@dataclass(frozen=True)
class Booking:
    idempotency_key: str
    lead_id: str
    jobber_client_id: str
    kind: str  # "job" or "assessment"
    jobber_parent_id: str
    jobber_item_id: str
    visit_type: str
    staff_id: str
    start_at: str
    end_at: str
    source: str = "lead"
    quote_id: str = ""
    summary: str = ""
    property_id: str = ""
    moved_from: str = ""
    moves: int = 0
    caller: str = ""
    cancelled: int = 0


@dataclass(frozen=True)
class Attempt:
    lead_id: str
    kind: str
    property_id: str
    start_at: str
    visit_type: str
    idempotency_key: str
    quote_id: str = ""


@dataclass(frozen=True)
class CampaignContact:
    ghl_contact_id: str
    jobber_client_id: str
    quote_id: str  # "" for a past customer
    list: str
    value: float
    queued_at: str
    released_at: str | None = None
    outcome: str | None = None
    lost_reason: str | None = None


CAMPAIGN_COLUMNS = ", ".join(field.name for field in fields(CampaignContact))
BOOKING_COLUMNS = ", ".join(field.name for field in fields(Booking))


class Store:
    def __init__(self, path: Path | str) -> None:
        # Only the server's one event loop uses it; tests start that on another thread.
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.add_columns()

    def add_columns(self) -> None:
        with self.db:
            for table, column, declared in ADDED_COLUMNS:
                found = self.db.execute(f"PRAGMA table_info({table})")
                if column not in {row["name"] for row in found}:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declared}")

    def tokens(self) -> Tokens | None:
        row = self.db.execute(
            "SELECT access_token, refresh_token, expires_at FROM oauth_tokens WHERE provider = ?",
            (PROVIDER,),
        ).fetchone()
        return Tokens(*row) if row else None

    def save_tokens(self, tokens: Tokens) -> None:
        with self.db:  # commits before returning
            self.db.execute(
                "INSERT OR REPLACE INTO oauth_tokens VALUES (?, ?, ?, ?)",
                (PROVIDER, tokens.access_token, tokens.refresh_token, tokens.expires_at),
            )

    def delete_tokens(self) -> None:
        with self.db:
            self.db.execute("DELETE FROM oauth_tokens WHERE provider = ?", (PROVIDER,))

    def save_booking(self, booking: Booking) -> None:
        values = asdict(booking) | {"ghl_contact_id": booking.lead_id}  # the lead id is both
        marks = ", ".join(f":{column}" for column in values)
        with self.db:
            self.db.execute(
                f"INSERT INTO bookings ({', '.join(values)}) VALUES ({marks})", values
            )

    def booking_by_key(self, idempotency_key: str) -> Booking | None:
        return self.find_booking("idempotency_key", idempotency_key)

    def booking_by_item(self, jobber_item_id: str) -> Booking | None:
        return self.find_booking("jobber_item_id", jobber_item_id)

    def booking_by_quote(self, quote_id: str) -> Booking | None:
        return self.find_booking("quote_id", quote_id) if quote_id else None

    def find_booking(self, column: str, value: str) -> Booking | None:
        row = self.db.execute(
            f"SELECT {BOOKING_COLUMNS} FROM bookings WHERE {column} = ? AND cancelled = 0",
            (value,),
        ).fetchone()
        return Booking(*row) if row else None

    def demo_bookings(self) -> list[Booking]:
        rows = self.db.execute(f"SELECT {BOOKING_COLUMNS} FROM bookings WHERE demo = 1 ORDER BY id")
        return [Booking(*row) for row in rows]

    def bookings_made_before(self, cutoff: str) -> list[Booking]:
        """Demo bookings created before cutoff (UTC, "YYYY-MM-DD HH:MM:SS"), oldest first."""
        rows = self.db.execute(
            f"SELECT {BOOKING_COLUMNS} FROM bookings WHERE demo = 1 AND created_at < ? ORDER BY id",
            (cutoff,),
        )
        return [Booking(*row) for row in rows]

    def forget_bookings(self, keys: Sequence[str]) -> None:
        with self.db:
            self.db.executemany(
                "DELETE FROM bookings WHERE idempotency_key = ?", [(key,) for key in keys]
            )

    def booking_to_move(
        self, lead_id: str, caller: str, visit_type: str, after: str
    ) -> Booking | None:
        """The newest demo booking of this type starting after `after` (UTC ISO) that is
        this caller's, or was made in this call."""
        row = self.db.execute(
            f"SELECT {BOOKING_COLUMNS} FROM bookings WHERE demo = 1 AND cancelled = 0"
            " AND visit_type = ? AND start_at > ?"
            " AND ((? != '' AND caller = ?) OR lead_id = ?)"
            " ORDER BY id DESC LIMIT 1",
            (visit_type, after, caller, caller, lead_id),
        ).fetchone()
        return Booking(*row) if row else None

    def bookings_of_caller(self, caller: str) -> list[Booking]:
        """Every demo booking from this caller's number, newest first. None for a hidden number."""
        if not caller:
            return []
        rows = self.db.execute(
            f"SELECT {BOOKING_COLUMNS} FROM bookings WHERE demo = 1 AND caller = ?"
            " ORDER BY id DESC",
            (caller,),
        )
        return [Booking(*row) for row in rows]

    def cancel_booking(self, key: str) -> None:
        """Marks the booking cancelled. Its key is retired too, so booking the same time
        again is a new booking, not 'already booked'."""
        with self.db:
            self.db.execute(
                "UPDATE bookings SET cancelled = 1, idempotency_key = idempotency_key || '#cancelled'"
                " WHERE idempotency_key = ? AND cancelled = 0",
                (key,),
            )

    def move_booking(
        self,
        key: str,
        parent_id: str,
        item_id: str,
        staff_id: str,
        start_at: str,
        end_at: str,
        kind: str,
    ) -> Booking:
        """One transaction: the row takes the new visit, the old parent is queued for removal."""
        with self.db:
            old = self.db.execute(
                "SELECT jobber_parent_id FROM bookings WHERE idempotency_key = ?", (key,)
            ).fetchone()
            self.db.execute(
                "UPDATE bookings SET moved_from = start_at, moves = moves + 1,"
                " jobber_parent_id = ?, jobber_item_id = ?, staff_id = ?, start_at = ?,"
                " end_at = ? WHERE idempotency_key = ?",
                (parent_id, item_id, staff_id, start_at, end_at, key),
            )
            if old and old[0] != parent_id:
                self.db.execute(
                    "INSERT OR IGNORE INTO stale_items VALUES (?, ?)",
                    (old[0], kind),  # a move keeps the visit type, so the kind
                )
        moved = self.booking_by_key(key)
        assert moved is not None
        return moved

    def clear_demo(self) -> None:
        """Empties what a demo run wrote. The Jobber tokens stay."""
        with self.db:
            self.db.execute("DELETE FROM bookings WHERE demo = 1")
            # Demo 2's campaign too: reset deletes its GHL contacts and `make lists` re-queues.
            tables = ("pending_bookings", "flagged_bookings", "audit_log", "campaign_contacts")
            for table in (*tables, "skip_log"):
                self.db.execute(f"DELETE FROM {table}")

    def save_attempt(self, attempt: Attempt) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO pending_bookings VALUES (?, ?, ?, ?, ?, ?, ?)",
                astuple(attempt),
            )

    def attempt(self, lead_id: str, kind: str) -> Attempt | None:
        row = self.db.execute(
            "SELECT * FROM pending_bookings WHERE lead_id = ? AND kind = ?", (lead_id, kind)
        ).fetchone()
        return Attempt(*row) if row else None

    def clear_attempt(self, lead_id: str, kind: str) -> None:
        with self.db:
            self.db.execute(
                "DELETE FROM pending_bookings WHERE lead_id = ? AND kind = ?", (lead_id, kind)
            )

    def flag(self, lead_id: str, kind: str, reason: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO flagged_bookings VALUES (?, ?, ?)", (lead_id, kind, reason)
            )

    def flag_reason(self, lead_id: str, kind: str) -> str | None:
        row = self.db.execute(
            "SELECT reason FROM flagged_bookings WHERE lead_id = ? AND kind = ?", (lead_id, kind)
        ).fetchone()
        return row["reason"] if row else None

    def save_campaign(self, contact: CampaignContact) -> None:
        """A later round for the same client and quote replaces the earlier one."""
        values = asdict(contact)
        marks = ", ".join(f":{column}" for column in values)
        with self.db:
            self.db.execute(
                f"INSERT OR REPLACE INTO campaign_contacts ({', '.join(values)}) VALUES ({marks})",
                values,
            )

    def campaign(
        self, jobber_client_id: str, ghl_contact_id: str | None = None
    ) -> list[CampaignContact]:
        """Rounds for this client, or for this contact under another client with its email."""
        rows = self.db.execute(
            f"SELECT {CAMPAIGN_COLUMNS} FROM campaign_contacts"
            " WHERE jobber_client_id = ? OR ghl_contact_id = ? ORDER BY id",
            (jobber_client_id, ghl_contact_id),
        )
        return [CampaignContact(*row) for row in rows]

    def unwon(self) -> list[CampaignContact]:
        rows = self.db.execute(
            f"SELECT {CAMPAIGN_COLUMNS} FROM campaign_contacts"
            " WHERE outcome IS NOT 'won' ORDER BY id"
        )
        return [CampaignContact(*row) for row in rows]

    def mark_won(self, row: CampaignContact) -> None:
        with self.db:
            self.db.execute(
                "UPDATE campaign_contacts SET outcome = 'won', lost_reason = NULL"
                " WHERE jobber_client_id = ? AND quote_id = ?",
                (row.jobber_client_id, row.quote_id),
            )

    def lead_clients(self, ghl_contact_id: str) -> set[str]:
        """The Jobber clients this contact was queued for."""
        rows = self.db.execute(
            "SELECT jobber_client_id FROM campaign_contacts WHERE ghl_contact_id = ?",
            (ghl_contact_id,),
        )
        return {row[0] for row in rows}

    def lead_quotes(self, ghl_contact_id: str) -> set[str]:
        """The quotes this contact was queued for; a past customer has none."""
        rows = self.db.execute(
            "SELECT quote_id FROM campaign_contacts"
            " WHERE ghl_contact_id = ? AND quote_id != ''",
            (ghl_contact_id,),
        )
        return {row[0] for row in rows}

    def close_lost(
        self, ghl_contact_id: str, jobber_client_id: str, quote_id: str, reason: str
    ) -> None:
        """One quote's rounds, or with no quote all of the client's. A recorded outcome
        stays."""
        with self.db:
            self.db.execute(
                "UPDATE campaign_contacts SET outcome = 'lost', lost_reason = ?"
                " WHERE ghl_contact_id = ? AND jobber_client_id = ? AND ? IN ('', quote_id)"
                " AND outcome IS NULL",
                (reason, ghl_contact_id, jobber_client_id, quote_id),
            )

    def waiting(self) -> list[CampaignContact]:
        """Queued, not yet started and not decided: the most valuable first."""
        rows = self.db.execute(
            f"SELECT {CAMPAIGN_COLUMNS} FROM campaign_contacts"
            " WHERE released_at IS NULL AND outcome IS NULL ORDER BY value DESC, id"
        )
        return [CampaignContact(*row) for row in rows]

    def released_on(self, day: date) -> int:
        """How many contacts were started that day, in the company's time."""
        row = self.db.execute(
            "SELECT COUNT(DISTINCT ghl_contact_id) FROM campaign_contacts"
            " WHERE substr(released_at, 1, 10) = ?",
            (day.isoformat(),),
        ).fetchone()
        return row[0]

    def claim(self, row: CampaignContact, at: str, cap: int) -> bool:
        """Marks the row started, unless that day already has `cap` contacts. One
        statement, so two runs cannot both take the last place."""
        with self.db:
            changed = self.db.execute(
                "UPDATE campaign_contacts SET released_at = :at"
                " WHERE jobber_client_id = :client AND quote_id = :quote"
                " AND released_at IS NULL AND (SELECT COUNT(DISTINCT ghl_contact_id)"
                " FROM campaign_contacts WHERE substr(released_at, 1, 10) = substr(:at, 1, 10))"
                " < :cap",
                {"at": at, "client": row.jobber_client_id, "quote": row.quote_id, "cap": cap},
            )
        return changed.rowcount == 1

    def log_skip(self, jobber_client_id: str, rule: str, at: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO skip_log (jobber_client_id, rule, at) VALUES (?, ?, ?)",
                (jobber_client_id, rule, at),
            )

    def skips(self) -> list[tuple[str, str]]:
        rows = self.db.execute("SELECT jobber_client_id, rule FROM skip_log ORDER BY id")
        return [(row[0], row[1]) for row in rows]

    def replied(self, message_id: str) -> bool:
        row = self.db.execute("SELECT 1 FROM n8n_replies WHERE message_id = ?", (message_id,))
        return row.fetchone() is not None

    def claim_reply(self, message_id: str, at: str) -> bool:
        """True for the first claim only. One statement, so two cannot both win."""
        with self.db:
            changed = self.db.execute(
                "INSERT OR IGNORE INTO n8n_replies VALUES (?, ?)", (message_id, at)
            )
        return changed.rowcount == 1

    def audit(
        self,
        tool: str,
        lead_id: str,
        args: Mapping[str, object],
        *,
        ok: bool,
        error: str | None = None,
        decision: str = "",
        ms: int | None = None,
    ) -> None:
        streets = known_streets(args)
        row = (
            tool,
            redact_value("lead_id", lead_id, streets),
            json.dumps(redact_args(args)),
            ok,
            error and scrub(error, streets),
            scrub(decision, streets),
            ms,
        )
        with self.db:
            self.db.execute(
                "INSERT INTO audit_log (tool, lead_id, args_redacted, ok, error, decision, ms)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                row,
            )

    def audit_rows(self, limit: int = 100) -> list[dict[str, object]]:
        rows = self.db.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(row) for row in rows]

    def count_inbound(self, since: str, who: str | None = None) -> int:
        """Calls let in since `since` (UTC, "YYYY-MM-DDTHH:MM:SS"), all or from one caller."""
        sql, args = "SELECT COUNT(*) FROM inbound_calls WHERE at > ?", [since]
        if who is not None:
            sql, args = sql + " AND who = ?", [*args, who]
        return self.db.execute(sql, args).fetchone()[0]

    def add_inbound(self, who: str, at: str, forget_before: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM inbound_calls WHERE at <= ?", (forget_before,))
            self.db.execute("INSERT INTO inbound_calls (who, at) VALUES (?, ?)", (who, at))

    def save_move(self, key: str, start_at: str, staff_id: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO pending_moves VALUES (?, ?, ?)", (key, start_at, staff_id))

    def pending_move(self, key: str) -> tuple[str, str] | None:
        row = self.db.execute(
            "SELECT start_at, staff_id FROM pending_moves WHERE idempotency_key = ?", (key,)
        ).fetchone()
        return (row[0], row[1]) if row else None

    def clear_move(self, key: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM pending_moves WHERE idempotency_key = ?", (key,))

    def stale_items(self) -> list[tuple[str, str]]:
        rows = self.db.execute("SELECT parent_id, kind FROM stale_items ORDER BY rowid")
        return [(row[0], row[1]) for row in rows]

    def forget_stale(self, parent_id: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM stale_items WHERE parent_id = ?", (parent_id,))

    def hide_summary(self, key: str) -> None:
        with self.db:
            self.db.execute("UPDATE bookings SET summary = '' WHERE idempotency_key = ?", (key,))

    def remember_call(self, call_id: str, who: str, at: str, forget_before: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM call_callers WHERE at <= ?", (forget_before,))
            self.db.execute("INSERT OR IGNORE INTO call_callers VALUES (?, ?, ?)", (call_id, who, at))

    def call_seen(self, call_id: str) -> bool:
        row = self.db.execute("SELECT 1 FROM call_callers WHERE call_id = ?", (call_id,))
        return row.fetchone() is not None

    def caller_of(self, call_id: str) -> str:
        row = self.db.execute("SELECT who FROM call_callers WHERE call_id = ?", (call_id,)).fetchone()
        return row[0] if row else ""

    def remember_call_client(self, call_id: str, slug: str, at: str, forget_before: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM call_clients WHERE at <= ?", (forget_before,))
            self.db.execute("INSERT OR IGNORE INTO call_clients VALUES (?, ?, ?)", (call_id, slug, at))

    def client_of(self, call_id: str) -> str:
        row = self.db.execute("SELECT slug FROM call_clients WHERE call_id = ?", (call_id,)).fetchone()
        return row[0] if row else ""
