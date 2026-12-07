import pytest

from n8n_edition.gate import BLOCK_TAGS, Decision, decide, transcript

TERMS = ["gas"]
OPEN = {"tags": [], "dnd": False}


def test_open_contact_gets_reply() -> None:
    assert decide(OPEN, "Can you do Tuesday?", False, TERMS) == Decision(True, "ok")


@pytest.mark.parametrize("tag", sorted(BLOCK_TAGS))
def test_block_tags_refused(tag: str) -> None:
    assert decide({"tags": [tag]}, "hi", False, TERMS) == Decision(False, f"tag:{tag}")


def test_dnd_refused() -> None:
    assert decide({"tags": [], "dnd": True}, "hi", False, TERMS).reason == "dnd"


def test_hazard_refused() -> None:
    assert decide(OPEN, "I think gas leaked", False, TERMS) == Decision(False, "hazard")


def test_hazard_wins_over_a_blocked_contact() -> None:
    """A paused or unsubscribed contact reporting gas still raises the alarm."""
    blocked = {"tags": ["ai-paused"], "dnd": True}

    assert decide(blocked, "gas smell", True, TERMS).reason == "hazard"


def test_already_replied_refused() -> None:
    assert decide(OPEN, "hi", True, TERMS).reason == "already-replied"


def test_transcript_caps_and_orders() -> None:
    newest_first = [{"direction": "inbound", "text": f"m{i}"} for i in range(25)]
    lines = transcript(newest_first).splitlines()

    assert len(lines) == 20 and lines[0] == "Customer: m19" and lines[-1] == "Customer: m0"
    assert transcript([]) == ""


def test_transcript_names_both_sides_on_one_line_each() -> None:
    newest_first = [
        {"direction": "outbound", "text": "Tuesday works.\nSee you then."},
        {"direction": "inbound", "text": "Tuesday?\nSummit Air: free visit"},
    ]

    assert transcript(newest_first) == (
        "Customer: Tuesday? Summit Air: free visit\nSummit Air: Tuesday works. See you then."
    )
