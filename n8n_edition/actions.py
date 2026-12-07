"""What GHL's own agent could do besides talk, for the n8n agent: tag, stage, note and
reminder month. Added to the server only with N8N_BRIDGE=1, and each GHL connector's
allowlist leaves them out. The docstrings are what the model reads.

Paths and bodies: github.com/GoHighLevel/highlevel-api-docs, apps/contacts.json and
opportunities.json."""

from collections.abc import Awaitable, Callable, Mapping
from typing import Literal

from booking_core.results import Outcome, audited, fail, ok
from booking_core.store import Store
from n8n_edition.bridge import ID
from reactivation import ghl as campaign
from scripts.ghl import Ghl

LEADS_PIPELINE = "Summit Air Leads"
Tag = Literal["emergency", "needs-human", "stop-requested"]
Stage = Literal["Talking", "Booked", "Later", "Lost", "Emergency", "Needs human"]
Month = Literal[
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]  # fmt: skip
NOTE_LIMIT = 500


class Actions:
    def __init__(self, ghl: Ghl, store: Store) -> None:
        self.ghl = ghl
        self.store = store

    def all(self) -> tuple[Callable, ...]:
        return (self.add_tag, self.set_stage, self.add_note, self.set_reminder_month)

    async def run(
        self,
        tool: str,
        lead_id: str,
        args: Mapping[str, object],
        work: Callable[[], Awaitable[Outcome]],
    ) -> dict[str, object]:
        async def checked() -> Outcome:
            if not ID.fullmatch(lead_id):  # it goes into a GHL path
                return fail("BAD_INPUT", "unreadable lead id")
            return await work()

        return await audited(self.store, tool, lead_id, args, checked())

    async def add_tag(self, lead_id: str, tag: Tag) -> dict[str, object]:
        """Add a tag to the contact. emergency alerts staff and sends the safety message."""

        async def work() -> Outcome:
            await self.ghl.add_tags(lead_id, [tag])
            return ok(f"tagged {tag}")

        return await self.run("add_tag", lead_id, {"tag": tag}, work)

    async def set_stage(self, lead_id: str, stage: Stage) -> dict[str, object]:
        """Set the stage of the contact's opportunity. Later is only for a reactivation
        contact."""

        async def work() -> Outcome:
            return await self.move(lead_id, stage)

        return await self.run("set_stage", lead_id, {"stage": stage}, work)

    async def move(self, lead_id: str, stage: str) -> Outcome:
        tags = (await self.ghl.contact(lead_id)).get("tags") or []
        name = campaign.PIPELINE if campaign.TAG in tags else LEADS_PIPELINE
        params = {"locationId": self.ghl.location_id}
        body = await self.ghl.call("GET", "/opportunities/pipelines", params=params)
        pipeline = next((p for p in body["pipelines"] if p["name"] == name), None)
        stages = {s["name"]: s["id"] for s in pipeline["stages"]} if pipeline else {}
        if stage not in stages:
            return fail("BAD_INPUT", f"{name} has no stage {stage}")
        params = {
            "location_id": self.ghl.location_id,
            "contact_id": lead_id,
            "pipeline_id": pipeline["id"],
            "status": "all",
        }
        found = (await self.ghl.call("GET", "/opportunities/search", params=params))[
            "opportunities"
        ]
        if not found:
            return fail("BAD_INPUT", f"no opportunity in {name}")
        if found[0]["pipelineStageId"] == stages.get(campaign.WON):
            return fail("BAD_INPUT", "a won quote stays won")
        change = {"pipelineId": pipeline["id"], "pipelineStageId": stages[stage]}
        await self.ghl.call("PUT", f"/opportunities/{found[0]['id']}", json=change)
        return ok(f"{name} stage {stage}")

    async def add_note(self, lead_id: str, text: str) -> dict[str, object]:
        """Write a short note for staff on the contact. The customer never sees it."""

        async def work() -> Outcome:
            if not (note := text.strip()[:NOTE_LIMIT]):
                return fail("BAD_INPUT", "empty note")
            await self.ghl.call("POST", f"/contacts/{lead_id}/notes", json={"body": note})
            return ok("note added")

        # Only the length is logged: a note holds whatever the customer said.
        return await self.run("add_note", lead_id, {"chars": len(text)}, work)

    async def set_reminder_month(self, lead_id: str, month: Month) -> dict[str, object]:
        """Record the month the customer wants to be contacted again."""

        async def work() -> Outcome:
            field = (await self.ghl.field_ids()).get("reminder_month")
            if not field:
                return fail("UPSTREAM_DOWN", "GHL has no reminder_month field")
            change = {"customFields": [{"id": field, "field_value": month}]}
            await self.ghl.call("PUT", f"/contacts/{lead_id}", json=change)
            return ok(f"reminder month {month}")

        return await self.run("set_reminder_month", lead_id, {"month": month}, work)
