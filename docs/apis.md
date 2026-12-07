# APIs

The server talks to two outside systems: Jobber, for customers, quotes and the calendar, and
GoHighLevel, for marketing contacts and the sales pipeline. While serving customers it adds
records and notes: it never changes a price or a quote.

## For developers

### Jobber

[GraphQL API](https://developer.getjobber.com/docs/), OAuth 2.0 with
[refresh token rotation](https://developer.getjobber.com/docs/building_your_app/refresh_token_rotation),
and a dated `X-JOBBER-GRAPHQL-VERSION` header. All calls go through one client
([jobber.py](../booking_core/jobber.py)) that handles tokens, paging, `userErrors` and the
[rate limits](https://developer.getjobber.com/docs/using_jobbers_api/api_rate_limits).

| Reads | Writes |
| ----- | ------ |
| `scheduledItems`, `visits`, `jobs` | `jobCreate`, `requestCreate` |
| `clients`, `client`, `property` | `clientCreate`, `propertyCreate` |
| `quotes`, `quote` | `quoteCreateNote`, `clientCreateNote` |

See [schedule.py](../booking_core/schedule.py), [directory.py](../booking_core/directory.py),
[quotes.py](../booking_core/quotes.py) and [lists.py](../reactivation/lists.py). Every collection
query passes `first:`. The scripts that seed and reset test data make further calls.

Two things worth knowing:

- A create whose reply is lost may still have happened. The server looks for the visit before
  trying again.
- A visit booked for an old quote is a request with an assessment, and its notes name the quote.

### GoHighLevel

[API reference](https://github.com/GoHighLevel/highlevel-api-docs). Used by the campaign code
([reactivation/ghl.py](../reactivation/ghl.py)) and the scripts
([scripts/ghl.py](../scripts/ghl.py)):

| Purpose | Calls |
| ------- | ----- |
| Contacts and tags | `POST /contacts/upsert`, `GET /contacts/search/duplicate`, `GET /contacts/{id}`, `POST` and `DELETE /contacts/{id}/tags` |
| Pipeline | `GET /opportunities/pipelines`, `GET /opportunities/search`, `POST /opportunities/`, `PUT /opportunities/{id}` |
| Custom fields | `GET /locations/{locationId}/customFields` |
| Test runs | `POST /conversations/messages/inbound`, `GET /conversations/search`, `POST /contacts/{id}/workflow/{workflowId}` |

Customer messages are sent by GHL's workflows and agents, not by this server.
