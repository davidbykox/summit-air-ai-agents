"""Archives what a demo run made in Jobber, which cannot delete it through the API.

Operations confirmed against the API schema, version 2026-09-25: see docs/apis.md."""

from collections.abc import Sequence

from booking_core.jobber import JobberClient, JobberError, JobberUnavailable
from booking_core.store import Booking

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
ARCHIVE_CLIENT = """
mutation ArchiveClient($id: EncodedId!) {
  clientArchive(clientId: $id) { userErrors { message path } }
}"""


async def cleanup(
    jobber: JobberClient, bookings: Sequence[Booking], busy_jobs: Sequence[str]
) -> list[str]:
    """Returns what Jobber refused. No answer at all stops the run instead."""
    work = [
        (CLOSE_JOB if booking.kind == "job" else ARCHIVE_REQUEST, booking.jobber_parent_id)
        for booking in bookings
    ]
    work += [(CLOSE_JOB, job_id) for job_id in busy_jobs]
    # Last: Jobber refuses to archive a client with open work.
    # A campaign's clients are seeded records that stay between runs.
    clients = dict.fromkeys(
        booking.jobber_client_id for booking in bookings if booking.source == "lead"
    )
    work += [(ARCHIVE_CLIENT, client_id) for client_id in clients]

    refused = []
    for mutation, item_id in work:
        try:
            await jobber.gql(mutation, {"id": item_id})
        except JobberUnavailable:
            raise
        except JobberError as error:
            refused.append(f"{item_id}: {error}")
    return refused
