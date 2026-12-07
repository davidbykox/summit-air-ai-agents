import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from booking_core.jobber import App, JobberClient
from booking_core.store import Store, Tokens

NOW = 1_000_000


class Wire:
    """A real JobberClient on a fake network: queued reply bodies in, sent requests kept."""

    def __init__(self, store: Store, *replies: dict) -> None:
        self.replies = list(replies)
        self.sent: list[dict] = []  # each request's {"query": ..., "variables": ...}
        self.client = JobberClient(
            httpx.AsyncClient(transport=httpx.MockTransport(self.handle)),
            store,
            App("client-id", "client-secret"),
            "2026-09-25",
            clock=lambda: NOW,
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(json.loads(request.content))
        reply = self.replies.pop(0)
        return httpx.Response(200, json=reply if "errors" in reply else {"data": reply})


@pytest.fixture
def wire(tmp_path: Path) -> Callable[..., Wire]:
    store = Store(tmp_path / "wire.db")
    store.save_tokens(Tokens("access-0", "refresh-0", NOW + 3600))
    return lambda *replies: Wire(store, *replies)
