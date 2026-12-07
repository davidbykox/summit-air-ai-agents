"""The demo week, kept in settings.local.yaml. `make reset` writes it; the server reads it."""

from datetime import date, datetime, time
from pathlib import Path

import yaml

from booking_core.settings import Settings, Strict


class DemoState(Strict):
    week: date  # the Monday the demo starts on
    busy_jobs: tuple[str, ...] = ()  # seeded Jobber jobs, closed by the next reset


def load_demo_state(path: Path) -> DemoState | None:
    if not path.exists():
        return None
    return DemoState.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def save_demo_state(path: Path, state: DemoState) -> None:
    text = yaml.safe_dump(state.model_dump(mode="json"), sort_keys=False)
    draft = path.with_suffix(".tmp")
    draft.write_text(text, encoding="utf-8")
    draft.replace(path)  # the server may be reading it


def demo_start(path: Path, settings: Settings) -> datetime | None:
    """The first moment the server may offer, if a demo week is set."""
    state = load_demo_state(path)
    return state and datetime.combine(state.week, time(), tzinfo=settings.tz)
