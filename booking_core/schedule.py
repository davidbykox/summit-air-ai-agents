"""Jobber's calendar: the real `booking.Schedule`.

Operations confirmed against the API schema, version 2026-09-25: see docs/apis.md."""

from collections.abc import Sequence
from datetime import datetime, time, timedelta

from booking_core.booking import BOOKED_MARK, Kind, NewVisit, Visit, VisitMismatch
from booking_core.clients import Property
from booking_core.jobber import JobberClient, JobberError
from booking_core.lookup import Upcoming
from booking_core.settings import Settings
from booking_core.slots import Busy

# What Jobber calls the two kinds, and the field that holds each one's parent.
ITEM_TYPES = {"job": ("Visit", "job"), "assessment": ("Assessment", "request")}

ITEM_FIELDS = """
  __typename id allDay startAt endAt
  assignedUsers(first: 10) { nodes { id } pageInfo { hasNextPage } }
"""
VISIT_FIELDS = "instructions property { id } job { id }"
ASSESSMENT_FIELDS = "instructions property { id } request { id }"
SCHEDULED = f"""
query Scheduled($filter: ScheduledItemsFilterAttributes!, $after: String) {{
  scheduledItems(filter: $filter, first: 50, after: $after) {{
    nodes {{
      {ITEM_FIELDS}
      ... on Visit {{ {VISIT_FIELDS} }}
      ... on Assessment {{ {ASSESSMENT_FIELDS} }}
    }}
    pageInfo {{ endCursor hasNextPage }}
  }}
}}"""
PROPERTY = """
query Property($id: EncodedId!) {
  property(id: $id) { id client { id } address { street postalCode } }
}"""
CREATE_JOB = f"""
mutation CreateJob($input: JobCreateAttributes!) {{
  jobCreate(input: $input) {{
    job {{ id visits(first: 2) {{ nodes {{ {ITEM_FIELDS} {VISIT_FIELDS} }} }} }}
    userErrors {{ message path }}
  }}
}}"""
CREATE_REQUEST = f"""
mutation CreateRequest($input: RequestCreateInput!) {{
  requestCreate(input: $input) {{
    request {{ id assessment {{ {ITEM_FIELDS} {ASSESSMENT_FIELDS} }} }}
    userErrors {{ message path }}
  }}
}}"""

CLOSE_JOB = """
mutation CloseJob($id: EncodedId!) {
  jobClose(jobId: $id, input: { modifyIncompleteVisitsBy: DESTROY_ALL }) {
    userErrors { message path }
  }
}"""
ARCHIVE_REQUEST = """
mutation ArchiveRequest($id: EncodedId!) {
  requestArchive(requestId: $id) { userErrors { message path } }
}"""


def title(visit_type: str) -> str:
    return visit_type.replace("_", "-").capitalize()


def assigned(node: dict) -> list[str] | None:
    """Everyone on the item, or None if that is nobody or cannot be told in full."""
    users = node["assignedUsers"]
    if not users or users["pageInfo"]["hasNextPage"]:
        return None
    return [user["id"] for user in users["nodes"]] or None


class JobberSchedule:
    def __init__(self, jobber: JobberClient, settings: Settings) -> None:
        self.jobber = jobber
        self.settings = settings

    def local(self, text: str) -> datetime:
        return datetime.fromisoformat(text).astimezone(self.settings.tz)

    def hours(self, node: dict) -> tuple[datetime, datetime]:
        start = self.local(node["startAt"])
        if node["endAt"] and not node["allDay"]:
            return start, self.local(node["endAt"])
        # No fixed hours: whole local days.
        last = self.local(node["endAt"] or node["startAt"]).date()
        midnight = time(tzinfo=self.settings.tz)
        return (
            datetime.combine(start.date(), midnight),
            datetime.combine(last + timedelta(days=1), midnight),
        )

    async def scheduled(self, start: datetime, end: datetime) -> list[dict]:
        """Every visit and assessment that overlaps or touches the range."""
        wanted = {
            # Without ALL, Jobber answers with an empty list: everyone would look free.
            "schedulingAspects": ["ALL"],
            "occursWithin": {"startAt": start.isoformat(), "endAt": end.isoformat()},
        }
        nodes = await self.jobber.every_node(SCHEDULED, {"filter": wanted}, ("scheduledItems",))
        kinds = {item_type for item_type, _ in ITEM_TYPES.values()}
        return [node for node in nodes if node["__typename"] in kinds and node["startAt"]]

    async def busy(self, start: datetime, end: datetime) -> list[Busy]:
        return [
            Busy(person, *self.hours(node))
            for node in await self.scheduled(start, end)
            for person in assigned(node) or [None]
        ]

    async def get_property(self, property_id: str) -> Property | None:
        try:
            node = (await self.jobber.gql(PROPERTY, {"id": property_id}))["property"]
        except JobberError as error:
            # Only this one means "not shaped like a Jobber id".
            if "$id of type EncodedId! was provided invalid value" in str(error):
                return None
            raise
        if not node or not node["client"]:
            return None
        address = node["address"]
        return Property(
            node["id"],
            node["client"]["id"],
            address["street"] or "",
            address["postalCode"] or "",
        )

    async def upcoming(
        self, property_ids: Sequence[str], start: datetime, end: datetime
    ) -> list[Upcoming]:
        wanted = set(property_ids)
        return [
            Upcoming(self.local(node["startAt"]), "visit" if node["__typename"] == "Visit" else "estimate")
            for node in await self.scheduled(start, end)
            if (node["property"] or {}).get("id") in wanted
        ]

    async def find_visit(self, property_id: str, start: datetime, kind: Kind) -> Visit | None:
        item_type, parent = ITEM_TYPES[kind]
        for node in await self.scheduled(start, start + timedelta(minutes=1)):
            if (
                node["__typename"] == item_type
                and (node["property"] or {}).get("id") == property_id
                and self.local(node["startAt"]) == start
                and (node["instructions"] or "").startswith(BOOKED_MARK)
            ):
                # The office may have unassigned it since: still the same booking.
                staff_id = (assigned(node) or [""])[0]
                return Visit(node[parent]["id"], node["id"], staff_id, *self.hours(node))
        return None

    async def create(self, kind: Kind, request: NewVisit) -> Visit:
        make = self.create_job if kind == "job" else self.create_assessment
        parent_id, node = await make(request)
        slot = request.slot
        # Jobber can report success and still make something else, so compare.
        if (
            not node
            or assigned(node) != [slot.staff_id]
            or not node["startAt"]
            or self.hours(node) != (slot.start, slot.end)
        ):
            raise VisitMismatch(
                f"{kind} {parent_id} was made without the requested time and person: "
                "check it in Jobber"
            )
        return Visit(parent_id, node["id"], slot.staff_id, *self.hours(node))

    async def create_job(self, request: NewVisit) -> tuple[str, dict | None]:
        slot = request.slot
        start, end = (moment.astimezone(self.settings.tz) for moment in (slot.start, slot.end))
        details = {
            "propertyId": request.property_id,
            "title": title(slot.visit_type),
            "instructions": request.notes,  # the visit inherits them
            "timeframe": {
                "startAt": start.date().isoformat(),
                "durationUnits": "DAYS",
                "durationValue": 1,
            },
            # No time zone field: Jobber reads these in the account's own zone.
            "scheduling": {
                "createVisits": True,
                "notifyTeam": False,
                "assignedTo": [slot.staff_id],
                "startTime": f"{start:%H:%M:%S}",
                "endTime": f"{end:%H:%M:%S}",
            },
            # VISIT_BASED is refused for a one-off visit.
            "invoicing": {"invoicingType": "FIXED_PRICE", "invoicingSchedule": "ON_COMPLETION"},
        }
        job = (await self.jobber.gql(CREATE_JOB, {"input": details}))["jobCreate"]["job"]
        visits = job["visits"]["nodes"]
        return job["id"], visits[0] if len(visits) == 1 else None

    async def create_assessment(self, request: NewVisit) -> tuple[str, dict | None]:
        slot = request.slot

        def when(moment: datetime) -> dict:
            local = moment.astimezone(self.settings.tz)
            return {
                "date": local.date().isoformat(),
                "time": f"{local:%H:%M:%S}",
                "timezone": self.settings.timezone,
            }

        details = {
            "clientId": request.client_id,
            "propertyId": request.property_id,
            "title": title(slot.visit_type),
            # One mutation: a refused assessment leaves no empty request behind.
            "assessment": {
                "instructions": request.notes,
                "schedule": {
                    "notifyTeam": False,
                    "teamMemberIdsToAssign": [slot.staff_id],
                    "startAt": when(slot.start),
                    "endAt": when(slot.end),
                },
            },
        }
        made = await self.jobber.gql(CREATE_REQUEST, {"input": details})
        created = made["requestCreate"]["request"]
        return created["id"], created["assessment"]

    async def remove(self, kind: Kind, parent_id: str) -> None:
        """Closes a job with its visits, or archives a request (its assessment stays)."""
        mutation = CLOSE_JOB if kind == "job" else ARCHIVE_REQUEST
        await self.jobber.gql(mutation, {"id": parent_id})
