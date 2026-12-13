"""The demo lines one server answers: Summit Air, plus a clients/<slug>.yaml for each other demo."""

import re
from dataclasses import dataclass
from pathlib import Path

from booking_core.settings import Settings, load_settings

DEFAULT_SLUG = "summit-air"
SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


@dataclass(frozen=True)
class Roster:
    by_slug: dict[str, Settings]

    def slug_for_number(self, number: str | None) -> str:
        """The client whose demo line was called. Any other number is Summit Air's."""
        for slug, settings in self.by_slug.items():
            if number and settings.demo_number == number:
                return slug
        return DEFAULT_SLUG


def load_roster(default_path: Path, clients_dir: Path) -> Roster:
    """Fails at startup, so a bad file never answers a call. No folder = Summit Air alone."""
    by_slug = {DEFAULT_SLUG: load_settings(default_path)}
    owners = {number: DEFAULT_SLUG for number in [by_slug[DEFAULT_SLUG].demo_number] if number}
    for path in sorted(clients_dir.glob("*.yaml")) if clients_dir.is_dir() else ():
        slug = path.stem
        if slug == DEFAULT_SLUG:
            raise ValueError(f"{path.name}: the slug {DEFAULT_SLUG!r} is reserved for settings.yaml")
        if not SLUG.fullmatch(slug):
            raise ValueError(f"{path.name}: the slug must be lowercase letters, digits and hyphens")
        settings = load_settings(path)
        if not settings.demo_number:
            raise ValueError(f"{path.name}: demo_number is empty; a client needs its own number")
        if settings.demo_number in owners:
            raise ValueError(
                f"{path.name}: demo_number is already {owners[settings.demo_number]}'s number"
            )
        owners[settings.demo_number] = slug
        by_slug[slug] = settings
    return Roster(by_slug)
