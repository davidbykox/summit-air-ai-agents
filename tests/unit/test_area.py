from pathlib import Path

import pytest

from booking_core.area import in_area, normalize_zip
from booking_core.settings import load_settings

SETTINGS = load_settings(Path(__file__).parents[2] / "settings.yaml")


@pytest.mark.parametrize("raw", ["10001", " 10001 ", "10001-1234", "100011234"])
def test_a_written_zip_becomes_five_digits(raw: str) -> None:
    assert normalize_zip(raw) == "10001"


@pytest.mark.parametrize(
    "raw",
    ["", "1000", "100012", "10001-12", "zip 10001", "{{contact.zip}}", "١٠٠٠١"],
)
def test_anything_else_is_not_a_zip(raw: str) -> None:
    assert normalize_zip(raw) is None


@pytest.mark.parametrize(
    ("raw", "served"),
    [("10001", True), ("10011-0001", True), ("10008", False), ("90210", False), ("", False)],
)
def test_only_listed_zips_are_in_the_service_area(raw: str, served: bool) -> None:
    assert in_area(raw, SETTINGS) is served
