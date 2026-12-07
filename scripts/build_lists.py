"""`make lists`: pulls Demo 2's two lists from Jobber and queues them in GHL.

Reads Jobber and writes GHL contacts and opportunities. It sends no message. Safe to run
again."""

import asyncio
import os
import sys

import httpx

from booking_core.jobber import JobberClient, JobberError
from booking_core.store import Store
from reactivation.ghl import board
from reactivation.lists import PAST, STALE, Report, build_lists, customers
from scripts.ghl import Ghl, GhlError
from server import JOBBER_TIMEOUT, SETTINGS_PATH, load_config, load_settings, required


def summary(report: Report) -> str:
    lines = [
        f"Queued stale quotes:   {report.queued[STALE]}",
        f"Queued past customers: {report.queued[PAST]}",
        f"Skipped: {sum(report.skipped.values())}",
    ]
    lines += [f"  {reason}: {count}" for reason, count in report.skipped.most_common()]
    return "\n".join(lines)


async def main() -> None:
    config = load_config(os.environ)
    token, location = (required(os.environ, name) for name in ("GHL_API_TOKEN", "GHL_LOCATION_ID"))
    settings = load_settings(SETTINGS_PATH)
    store = Store(config.db_path)
    async with httpx.AsyncClient(timeout=JOBBER_TIMEOUT) as http:
        ghl = Ghl(http, token, location)
        # First: a missing pipeline or field stops the run before Jobber is read.
        target = await board(ghl)
        jobber = JobberClient(http, store, config.jobber, config.jobber_api_version)
        now = settings.local_now()
        people = await customers(jobber, settings, now)
        report = await build_lists(people, target, ghl, store, settings, now)
    print(summary(report))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (ValueError, JobberError, GhlError) as error:
        sys.exit(f"building the lists failed: {error}")
