"""Prints a GHL agent's prompt, with every business fact taken from settings.yaml.

The lead agent's by default; `python -m prompt.build_prompt reactivation` for Demo 2's."""

import sys
from itertools import groupby
from pathlib import Path
from typing import get_args

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from booking_core.settings import Settings, Weekday, load_settings

HERE = Path(__file__).parent
SETTINGS_PATH = HERE.parent / "settings.yaml"
LEAD = "system.md.j2"


def hours_text(settings: Settings) -> str:
    """Days in a row with the same hours share one entry: "Mon-Fri 8:00 AM to 6:00 PM"."""
    parts = []
    for window, group in groupby(get_args(Weekday), key=settings.hours.get):
        days = [day.title() for day in group]
        name = days[0] if len(days) == 1 else f"{days[0]}-{days[-1]}"
        if window is None:
            parts.append(f"{name} closed")
        else:
            start, end = (f"{edge:%I:%M %p}".lstrip("0") for edge in window)
            parts.append(f"{name} {start} to {end}")
    return "; ".join(parts)


def render(settings: Settings, template: str = LEAD) -> str:
    env = Environment(
        loader=FileSystemLoader(HERE),
        undefined=StrictUndefined,  # a misspelt fact fails the build
        trim_blocks=True,
        keep_trailing_newline=True,
    )
    return env.get_template(template).render(
        company=settings.company,
        timezone=settings.timezone,
        hours=hours_text(settings),
        zips=", ".join(settings.service_zips),
        fee=settings.diagnostic_fee,
        fee_waived=settings.fee_waived_if_repair,
        safety_message=settings.safety_message,
        reactivation=settings.reactivation,
    )


if __name__ == "__main__":
    template = f"{sys.argv[1]}.md.j2" if sys.argv[1:] else LEAD
    print(render(load_settings(SETTINGS_PATH), template), end="")
