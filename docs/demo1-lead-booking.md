# A 10pm lead, booked into Jobber before anyone gets to work

A homeowner fills in the website form at 10pm because the furnace is making noise. Nobody answers
until morning, and by then they have called someone else. GoHighLevel's AI can reply, but it cannot
check Jobber's schedule or create the client, job and visit. This build connects the two, with
safety rules the AI cannot break.

![Illustration: a late-night chat lead and the repair visit on the Jobber schedule](images/illustration-lead-booking.png)

| The lead says | The AI |
| ------------- | ------ |
| "No heat" or "AC is out" | Offers an emergency time today or tomorrow |
| Repair or tune-up | Offers open times from Jobber and books |
| "How much to replace?" | Books an estimate with the comfort advisor |
| "How much will it cost?" | Gives the diagnostic fee and nothing else |
| A ZIP outside the area | Declines politely |
| Gas or carbon monoxide | Safety message, no booking; form and email leads also alert staff |
| Billing, unclear or upset | Hands off to a person |

**Results:** the demo passed. Form, chat and email leads each got a reply within 60 seconds.

Also runs in [n8n](n8n-edition.md).

I package the GHL side as a snapshot: [snapshot test](snapshot.md).

[Watch the 3-minute walkthrough](https://www.loom.com/share/7ee3fc577d794aa989518c9c05745dc5)

## For developers

See [how it works](how-it-works.md), [the tools](connector-and-tools.md) and
[testing](testing.md).
