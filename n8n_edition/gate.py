"""Whether the AI may answer, and what it is told was said. No network."""

from collections.abc import Iterable
from dataclasses import dataclass

from booking_core.safety import find_hazard
from scripts.ghl import dnd_on

BLOCK_TAGS = frozenset({"ai-paused", "needs-human", "emergency", "stop-requested"})


@dataclass(frozen=True)
class Decision:
    reply: bool
    reason: str  # "ok", "hazard", "dnd", "tag:<name>", "already-replied"; see bridge too


def decide(
    contact: dict, text: str, already_replied: bool, hazard_terms: Iterable[str]
) -> Decision:
    # Hazard first: nothing about the contact may hide a gas or CO report.
    if find_hazard(text, hazard_terms):
        return Decision(False, "hazard")
    if dnd_on(contact):
        return Decision(False, "dnd")
    if blocked := sorted(BLOCK_TAGS.intersection(contact.get("tags") or [])):
        return Decision(False, f"tag:{blocked[0]}")
    if already_replied:
        return Decision(False, "already-replied")
    return Decision(True, "ok")


def transcript(messages: list[dict], limit: int = 20) -> str:
    """The last `limit` messages, given newest first, written oldest first."""
    speakers = {"inbound": "Customer", "outbound": "Summit Air"}
    # One line each, so a customer's line break cannot pose as something we said.
    return "\n".join(
        f"{speakers[m['direction']]}: {' '.join(m['text'].split())}"
        for m in reversed(messages[:limit])
    )
