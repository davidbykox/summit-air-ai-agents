"""Strips phone numbers, streets and email names before anything is logged."""

import re
from collections.abc import Mapping

from booking_core.area import normalize_zip

MAX_CHARS = 200
ID_KEYS = ("lead_id", "client_id", "property_id", "slot_id", "quote_id")
# An id has no spaces and at least one letter, so a phone number cannot pass as one.
ID_VALUE = re.compile(r"(?=.*[A-Za-z])[A-Za-z0-9_=+/.{}-]+")
# Space, punctuation, and the dashes and bullets phones get pasted with.
SEPARATOR = r"[\s().+/_,·‐-―•−-]"
# A date is tried first, so the phone pattern does not eat it.
PHONE_OR_DATE = re.compile(
    r"(?P<date>(?<!\d)\d{4}-\d{2}-\d{2}(?!\d))"
    rf"|(?<!\d)\+?\(?\d(?:{SEPARATOR}{{0,3}}\d){{6,}}(?!\d)"
)
STREET = re.compile(
    r"\b\d{1,6}[a-z]?\s+(?:[\w'-]+\.?\s+){0,6}"
    r"(?:street|st|avenue|ave|road|rd|boulevard|blvd|drive|dr|lane|ln|court|ct|place|pl|way"
    r"|terrace|ter|circle|cir|highway|hwy|parkway|pkwy|square|sq|plaza|trail|walk|loop|alley"
    r"|row|pike|broadway)\b\.?",
    re.IGNORECASE,
)
# Starts only at the beginning of a run, or a long argument takes minutes to scan.
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@(?=[\w-]+\.)")


def mask_phone(match: re.Match[str]) -> str:
    if match["date"]:
        return match["date"]
    return "***" + re.sub(r"\D", "", match[0])[-4:]


def scrub(text: str, streets: tuple[str, ...] = ()) -> str:
    """Free text made safe to keep, then cut to length (in that order)."""
    # Streets we were told about go first: some match no pattern ("42 Elmwood").
    for street in streets:
        spaced = r"\s+".join(map(re.escape, street.split()))
        text = re.sub(spaced, "[street]", text, flags=re.IGNORECASE)
    text = EMAIL.sub("***@", text)
    text = PHONE_OR_DATE.sub(mask_phone, text)
    return STREET.sub("[street]", text)[:MAX_CHARS]


def known_streets(args: Mapping[str, object]) -> tuple[str, ...]:
    street = str(args.get("street") or "").strip(" .,")
    return (street,) if street else ()


def redact_value(key: str, value: object, streets: tuple[str, ...]) -> object:
    if value is None or isinstance(value, bool):
        return value
    text = str(value)
    if key in ID_KEYS and ID_VALUE.fullmatch(text):
        return text
    if key == "street":
        return "[street]"
    if key == "phone":  # however it is written, only the last 4 digits stay
        digits = re.sub(r"\D", "", text)
        return "***" + (digits[-4:] if len(digits) > 4 else "")
    if key == "zip" and (zip_code := normalize_zip(text)):
        return zip_code
    return scrub(text, streets)


def redact_args(args: Mapping[str, object]) -> dict[str, object]:
    streets = known_streets(args)
    return {key: redact_value(key, value, streets) for key, value in args.items()}
