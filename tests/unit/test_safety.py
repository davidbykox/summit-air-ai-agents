from pathlib import Path

import pytest

from booking_core.safety import find_hazard
from booking_core.settings import load_settings

TERMS = load_settings(Path(__file__).parents[2] / "settings.yaml").hazard_terms


@pytest.mark.parametrize("term", TERMS)
def test_every_term_matches_in_mixed_case_inside_a_sentence(term: str) -> None:
    assert find_hazard(f"Help, {term.title()} in the basement!", TERMS) is not None


@pytest.mark.parametrize(
    "text",
    [
        "Gas-leak by the furnace",
        "there is a gas\n  leak",
        "both CO detectors are beeping",
        "it smells like rotten eggs",
        "Carbon Monoxide.",
        "gas leakage near the meter",
        "the pipe has a gas leaking joint",
        "the line gas leaked overnight",
        "the C.O. alarm is going off",
        "my c.o. detector chirps",
        "the gas is leaking",
        "I smelled gas last night",
        "I smell natural gas",
        "a smell of natural gas",
    ],
)
def test_punctuation_spacing_and_plurals_still_match(text: str) -> None:
    assert find_hazard(text, TERMS) is not None


@pytest.mark.parametrize(
    "text",
    [
        "gas furnace not starting",
        "my taco alarm app crashed",  # "co alarm" inside another word
        "the vegas leakage report",  # "gas leak" inside two other words
        "AC is out",
        "",
    ],
)
def test_ordinary_requests_do_not_match(text: str) -> None:
    assert find_hazard(text, TERMS) is None


def test_the_matched_term_is_returned_for_the_audit_log() -> None:
    assert find_hazard("I think I have a GAS LEAK", TERMS) == "gas leak"
