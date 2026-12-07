from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from booking_core.settings import load_settings
from booking_core.slots import BadSlot, Slot, SlotExpired, sign, verify

SETTINGS = load_settings(Path(__file__).parents[2] / "settings.yaml")
NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 30, 7, tzinfo=NY)
TTL = timedelta(minutes=SETTINGS.slot_token_ttl_minutes)
KEY = b"k" * 32
SLOT = Slot(
    datetime(2026, 12, 1, 10, tzinfo=NY),
    datetime(2026, 12, 1, 11, 30, tzinfo=NY),
    SETTINGS.staff.techs[0],
    "repair",
)
TOKEN = sign(SLOT, "lead-A", KEY, NOW, SETTINGS)


def test_a_signed_slot_comes_back_unchanged_until_it_expires() -> None:
    last_moment = NOW + TTL - timedelta(seconds=1)

    slot = verify(TOKEN, "lead-A", KEY, last_moment, SETTINGS)

    assert slot == SLOT
    assert slot.start.tzinfo == NY


def change_one_character(token: str, index: int) -> str:
    other = "A" if token[index] != "A" else "B"
    return token[:index] + other + token[index + 1 :]


@pytest.mark.parametrize(
    "token",
    [
        change_one_character(TOKEN, 5),  # the slot
        change_one_character(TOKEN, len(TOKEN) - 1),  # the signature
        TOKEN[:-4],
        TOKEN.split(".")[0],
        "",
        "{{slot_id}}",
        "é.é",
        "\ud800",
    ],
)
def test_a_tampered_or_made_up_token_fails(token: str) -> None:
    with pytest.raises(BadSlot):
        verify(token, "lead-A", KEY, NOW, SETTINGS)


def test_a_token_signed_with_another_key_fails() -> None:
    with pytest.raises(BadSlot):
        verify(TOKEN, "lead-A", b"x" * 32, NOW, SETTINGS)


def test_one_leads_token_is_rejected_for_another_lead() -> None:
    with pytest.raises(BadSlot):
        verify(TOKEN, "lead-B", KEY, NOW, SETTINGS)


def test_an_expired_token_fails_but_still_names_its_slot() -> None:
    # Booking looks for an earlier booking of this slot before it reports expiry.
    with pytest.raises(SlotExpired) as expired:
        verify(TOKEN, "lead-A", KEY, NOW + TTL, SETTINGS)

    assert expired.value.slot == SLOT


def test_an_expired_token_for_another_lead_names_no_slot() -> None:
    with pytest.raises(BadSlot):
        verify(TOKEN, "lead-B", KEY, NOW + TTL, SETTINGS)


@pytest.mark.parametrize("lead_id", ["", "   ", "{{contact.id}}"])
def test_a_missing_or_unfilled_lead_id_is_refused(lead_id: str) -> None:
    with pytest.raises(BadSlot, match="lead"):
        sign(SLOT, lead_id, KEY, NOW, SETTINGS)
    with pytest.raises(BadSlot, match="lead id"):
        verify(TOKEN, lead_id, KEY, NOW, SETTINGS)


def test_a_short_key_is_refused() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        sign(SLOT, "lead-A", b"", NOW, SETTINGS)
    with pytest.raises(ValueError, match="32 bytes"):
        verify(TOKEN, "lead-A", b"short", NOW, SETTINGS)
