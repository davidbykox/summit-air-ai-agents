import asyncio
import json
from pathlib import Path

import httpx
import pytest

from booking_core.store import Store
from n8n_edition.actions import Actions
from scripts.ghl import Ghl

PIPELINES = [
    {
        "id": "p-lead",
        "name": "Summit Air Leads",
        "stages": [{"id": "l-talk", "name": "Talking"}, {"id": "l-book", "name": "Booked"}],
    },
    {
        "id": "p-react",
        "name": "Reactivation",
        "stages": [
            {"id": "r-book", "name": "Booked"},
            {"id": "r-later", "name": "Later"},
            {"id": "r-won", "name": "Won"},
        ],
    },
]


class FakeGhl:
    def __init__(self) -> None:
        self.tags: list[str] = []
        self.stage = "l-talk"
        self.writes: list[tuple[str, str, dict]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method != "GET":
            self.writes.append((request.method, path, json.loads(request.content)))
            return httpx.Response(200, json={})
        if path == "/contacts/c1":
            return httpx.Response(200, json={"contact": {"id": "c1", "tags": self.tags}})
        if path == "/opportunities/pipelines":
            return httpx.Response(200, json={"pipelines": PIPELINES})
        if path == "/opportunities/search":
            found = {"id": f"o-{request.url.params['pipeline_id']}", "pipelineStageId": self.stage}
            return httpx.Response(200, json={"opportunities": [found]})
        if path == "/locations/loc/customFields":
            field = {"fieldKey": "contact.reminder_month", "id": "f-month"}
            return httpx.Response(200, json={"customFields": [field]})
        return httpx.Response(404, json={})


@pytest.fixture
def ghl() -> FakeGhl:
    return FakeGhl()


@pytest.fixture
def actions(tmp_path: Path, ghl: FakeGhl) -> Actions:
    http = httpx.AsyncClient(transport=httpx.MockTransport(ghl.handle))
    return Actions(Ghl(http, "token", "loc"), Store(tmp_path / "app.db"))


@pytest.mark.parametrize(
    "tags,pipeline,stage_id", [([], "p-lead", "l-book"), (["react"], "p-react", "r-book")]
)
def test_the_stage_is_set_in_the_contacts_own_pipeline(
    actions: Actions, ghl: FakeGhl, tags: list[str], pipeline: str, stage_id: str
) -> None:
    ghl.tags = tags

    assert asyncio.run(actions.set_stage("c1", "Booked")) == {"ok": True}
    assert ghl.writes == [
        (
            "PUT",
            f"/opportunities/o-{pipeline}",
            {"pipelineId": pipeline, "pipelineStageId": stage_id},
        )
    ]


def test_a_won_quote_is_never_moved(actions: Actions, ghl: FakeGhl) -> None:
    ghl.tags, ghl.stage = ["react"], "r-won"

    assert asyncio.run(actions.set_stage("c1", "Later"))["ok"] is False
    assert ghl.writes == []


def test_tag_note_and_month_are_written(actions: Actions, ghl: FakeGhl) -> None:
    asyncio.run(actions.add_tag("c1", "needs-human"))
    asyncio.run(actions.add_note("c1", "Follow up Friday"))
    asyncio.run(actions.set_reminder_month("c1", "April"))

    assert ghl.writes == [
        ("POST", "/contacts/c1/tags", {"tags": ["needs-human"]}),
        ("POST", "/contacts/c1/notes", {"body": "Follow up Friday"}),
        ("PUT", "/contacts/c1", {"customFields": [{"id": "f-month", "field_value": "April"}]}),
    ]


def test_a_lead_id_that_is_not_an_id_never_reaches_ghl(actions: Actions, ghl: FakeGhl) -> None:
    result = asyncio.run(actions.add_tag("../opportunities", "emergency"))

    assert result == {"ok": False, "error": "BAD_INPUT"}
    assert ghl.writes == []
