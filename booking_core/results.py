"""What every tool returns, and how a call that ran gets its audit row."""

import asyncio
import logging
import time
import traceback
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from typing import Literal

from booking_core.jobber import JobberError
from booking_core.store import Store

ErrorCode = Literal[
    "OUT_OF_AREA",
    "NO_SLOTS",
    "SLOT_TAKEN",
    "SLOT_EXPIRED",
    "SAFETY_BLOCK",
    "QUOTE_CLOSED",
    "BAD_INPUT",
    "CANNOT_MOVE",
    "CANNOT_CANCEL",
    "NO_CALLER_ID",
    "UPSTREAM_DOWN",
]

log = logging.getLogger("summit")
# asyncio keeps only weak references to tasks: hold each until it ends.
running: set[asyncio.Task] = set()


@dataclass(frozen=True)
class Outcome:
    reply: dict[str, object]  # what the model sees
    decision: str  # why, for the audit log


def ok(decision: str, **data: object) -> Outcome:
    return Outcome({"ok": True, **data}, decision)


def fail(error: ErrorCode, decision: str, **data: object) -> Outcome:
    return Outcome({"ok": False, "error": error, **data}, decision)


async def audited(
    store: Store,
    tool: str,
    lead_id: str,
    args: Mapping[str, object],
    work: Awaitable[Outcome],
) -> dict[str, object]:
    """Shielded: if the caller hangs up, a booking still finishes and is still recorded."""
    task = asyncio.create_task(record(store, tool, lead_id, args, work))
    running.add(task)
    task.add_done_callback(running.discard)
    return await asyncio.shield(task)


async def record(
    store: Store,
    tool: str,
    lead_id: str,
    args: Mapping[str, object],
    work: Awaitable[Outcome],
) -> dict[str, object]:
    started = time.monotonic()
    try:
        outcome = await work
    except JobberError as error:
        outcome = fail("UPSTREAM_DOWN", f"Jobber failed: {error}")
    except Exception as error:
        name = type(error).__name__
        # Where it broke, not the message: that may hold a customer's details.
        frames = "".join(traceback.format_tb(error.__traceback__))
        log.error("%s crashed: %s\n%s", tool, name, frames)
        outcome = fail("UPSTREAM_DOWN", f"server error: {name}")
    store.audit(
        tool,
        lead_id,
        args,
        ok=bool(outcome.reply["ok"]),
        error=outcome.reply.get("error"),
        decision=outcome.decision,
        ms=round((time.monotonic() - started) * 1000),
    )
    return outcome.reply
