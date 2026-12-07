# Guardrails

An AI can be talked out of an instruction. So the rules that matter are written as ordinary
program code that the AI cannot argue with, and each one has an automated test.

## For developers

Tests are in [`tests/unit/`](../tests/unit). Run them with `make test`.

| Rule: what it stops | Enforced in | Tests that prove it |
| ------------------- | ----------- | ------------------- |
| **Gas or CO:** booking a visit when the wording matches a [phrase list](../settings.yaml) | `find_hazard` ([safety.py](../booking_core/safety.py)), the first check in `Bookings.book` ([booking.py](../booking_core/booking.py)) | `test_gas_or_co_wording_never_reaches_the_calendar`, `test_gas_wording_stops_a_reconfirm_before_anything_is_read` |
| **Service area:** visits outside the listed ZIPs | the `service_zips` check when times are offered and again on the property at booking ([booking.py](../booking_core/booking.py)) | `test_a_property_outside_the_area_is_refused` |
| **Free slots only:** invented or taken times | `free_slots`, `verify` ([slots.py](../booking_core/slots.py)): times are signed and the calendar is re-read | `test_a_tampered_or_made_up_token_fails`, `test_a_slot_taken_since_the_offer_comes_back_with_two_others` |
| **Visit length:** wrong duration or wrong person | `visit_types` ([settings.yaml](../settings.yaml)), applied in [slots.py](../booking_core/slots.py) | `test_each_tool_books_only_its_own_visit_types`, `test_a_retry_does_not_confirm_a_visit_made_wrong` |
| **No double booking:** retries and races | `booking_key` and per-staff locks ([booking.py](../booking_core/booking.py)) | `test_two_retries_at_once_make_one_job`, `test_two_leads_at_once_cannot_both_take_the_time` |
| **No duplicate clients** | `Clients.find_or_create` ([clients.py](../booking_core/clients.py)): phone, then email | `test_a_returning_customer_is_matched_by_phone`, `test_two_calls_at_once_create_one_client` |
| **Quiet hours:** campaign starts at night | `sending_hours` ([release.py](../reactivation/release.py)) | `test_contacts_start_only_between_9am_and_quiet_hours` |
| **Daily send cap** | `release_batch` ([release.py](../reactivation/release.py)), `Store.claim` ([store.py](../booking_core/store.py)) | `test_two_runs_on_one_day_start_one_days_cap_in_total` |
| **Skip rules:** do-not-contact, open work, recent campaign | `skip_reason` ([lists.py](../reactivation/lists.py)), run again before each start | `test_each_skip_rule`, `test_a_contact_ruled_out_after_queueing_stays_queued` |
| **Prices:** setting or being handed another price | `get_quote` returns the stored total, blanks `$` amounts in quote text, and no tool takes a price ([quotes.py](../booking_core/quotes.py)); quote titles that look like an offer are kept out of emails ([ghl.py](../reactivation/ghl.py)) | `test_a_quote_is_read_with_its_total_and_no_other_price`, `test_a_title_that_could_state_a_price_or_offer_is_not_sent` |
| **Closed quotes:** booking one already approved | the quote is re-read inside `Bookings.book` | `test_a_quote_that_is_no_longer_open_cannot_be_booked` |
| **Privacy:** phone numbers and streets in logs | [redact.py](../booking_core/redact.py) | `test_no_audit_row_holds_a_full_phone_number`, `test_no_audit_row_holds_a_street` |

### What lives outside the server

- **Unlisted hazard wording.** The server matches phrases, so a new way of describing a leak can
  slip past it. The agent's instructions cover gas and CO in any words, and the list grows as
  wordings are found.
- **Reply wording.** GHL sends the agent's text, so the server cannot filter it. The prompt limits
  which dollar figures may be said, and the [scenario runner](../scripts/reply_scenarios.py) fails
  a run that states any other.
- **Staff takeover.** A GHL workflow tags a contact `ai-paused` when a person replies, and the
  reply workflow stops there. The server also refuses to *start* a campaign for a tagged contact
  (`test_what_ghl_says_can_hold_a_contact_back`).
- **Website chat.** The chat agent has no workflow check in front of it: the safety wording comes
  from its instructions, and the booking tools still refuse hazard wording.
- **Each agent sees only its own tools,** set in the GHL connector
  ([details](connector-and-tools.md)).

## The audit log

Every tool call writes one row with the reason for its outcome.

![Audit log: offered and booked rows, and a red row where a gas message was blocked](images/audit-log.png)

_Rows from test conversations. The red top row is a direct call to the booking code, made to show the block._
