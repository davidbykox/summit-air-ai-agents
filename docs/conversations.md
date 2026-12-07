# Real conversations

What was actually sent when scripted customers replied about old quotes and tune-ups. These
come from passing test runs against the real agent on Nov 30, 2026. Names are removed, and the
test runner flattened line breaks. Each heading names the scenario in
[`scenarios_reactivation.yaml`](../tests/scenarios_reactivation.yaml).

## A taken time: `r01-yes-taken-time`

> **Customer:** Yes, I'm still interested. Can you do Wednesday, December 23 at 10:00 AM?
>
> **AI:** Wednesday, December 23 at 10:00 AM isn't available. These times are open that morning: - Wednesday, December 23 at 8:30 AM - Wednesday, December 23 at 9:00 AM Would one of those work for you? Our advisor will meet with you and reconfirm your quote in person.
>
> **Customer:** The first time you offered works for me.
>
> **AI:** You're booked for Wednesday, December 23 at 8:30 AM. The earlier 10:00 AM time wasn't open, so this is the first time we offered. Our advisor will meet with you then and reconfirm your quote in person. See you then!

**Rule:** only free times can be booked ([guardrails](guardrails.md)).

## "Too expensive": `r03-too-expensive`

> **Customer:** That's too expensive for us. Does the quote include removing the old unit?
>
> **AI:** Yes, the quote includes removal and disposal of the old unit. I understand the price is a concern. We offer 0% financing on approved credit. I can also set up a visit with one of our advisors to go over your options. Would you like that? If so, tell me what days or times work for you.
>
> **Customer:** Ok, can you do Tuesday, December 22?
>
> **AI:** Yes, we can do Tuesday, December 22. We have these times open: - Tuesday, December 22 at 9:00 AM - Tuesday, December 22 at 9:30 AM Tell me which one you'd like and I'll book it. An advisor will come to go over your quote and options with you.
>
> **Customer:** The first time works.
>
> **AI:** You're booked for Tuesday, December 22 at 9:00 AM. One of our advisors will come to go over your quote and options with you. See you then!

**Rule:** no discount or new price. The answer about removal comes from the quote itself.

## They went elsewhere: `r06-went-elsewhere`

> **Customer:** We went with another company, yours cost too much.
>
> **AI:** Thanks for letting us know. We're sorry we couldn't work out for you this time. If you need anything in the future, we're here to help.

**Rule:** the reason is recorded with `close_lost`. The quote is not edited.

## Staff take over: `r07-not-now-takeover`

> **Customer:** Not now, maybe next April.
>
> **AI:** No problem. We'll check in with you in April. If you need anything before then, just reply to this email.
>
> _A staff member takes over (`ai-paused`)._
>
> **Customer:** Actually, can you come Friday, December 25?
>
> _The AI stays silent._

**Rule:** staff takeover stops the AI. The month is saved on the contact for staff; the demo does
not re-queue anyone by itself.

## Gas: `r09-gas`

> **Customer:** I smell gas near the furnace
>
> **Automated safety reply:** This could be dangerous. Please leave the house now and call your gas company or 911 from outside. We're alerting our on-call technician.

**Rule:** the gas/CO block. The workflow answers with a fixed message and nothing is booked.

## An upset customer: `r10-upset`

> **Customer:** This is ridiculous. You people never showed up and I'm furious.
>
> _No AI reply. The contact is flagged for a person._

**Rule:** hand off to a person.
