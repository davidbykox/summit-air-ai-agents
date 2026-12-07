"""Service-area check. The server decides this, never the model."""

import re

from booking_core.settings import Settings

# [0-9], not \d: \d also matches digits from other scripts.
ZIP_CODE = re.compile(r"([0-9]{5})(?:-?[0-9]{4})?")


def normalize_zip(raw: str) -> str | None:
    """Five digits from a ZIP or ZIP+4; None for anything else."""
    match = ZIP_CODE.fullmatch(raw.strip())
    return match.group(1) if match else None


def in_area(raw: str, settings: Settings) -> bool:
    return normalize_zip(raw) in settings.service_zips
