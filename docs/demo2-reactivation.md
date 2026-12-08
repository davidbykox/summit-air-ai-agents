# When an old quote writes back, the AI books the visit

Most home service businesses have two piles nobody works: quotes that went quiet, and past
customers due for a tune-up. Jobber can send quote follow-ups
([Connect plan and up](https://help.getjobber.com/hc/en-us/articles/24244124296471)), but when a
customer writes back, someone has to answer. This assistant answers, handles "too expensive" and
"can you do Tuesday?", and books the visit into Jobber.

![Illustration: a "too expensive" reply and the advisor visit it ends in](images/illustration-quote-reply.png)

_An illustration. In Jobber, the visit's notes name the quote._

1. **A list from Jobber:** quotes 30 to 180 days old that were never accepted, and customers due
   for a tune-up.
2. **Plain template emails,** up to three over 10 days, start the conversations.
3. **The AI answers every reply** until there is a booking, a clear no or a hand-off.

| The customer says | The AI |
| ----------------- | ------ |
| "Yes" to the old quote | Books an advisor visit to confirm it |
| "Can you do Tuesday?" | Checks Jobber, offers that day or the nearest, books |
| "Too expensive" | Mentions financing, offers an advisor visit |
| "I got a cheaper quote" | Does not match or discount; offers a visit |
| "Is that price still good?" | Gives the quote's total as written |
| "Maybe next April" | Notes the month |
| "We went with someone else" | Thanks them, records the reason |
| "I smell gas" | Safety message, no booking |

**Results:** the demo passed, with [7 live reply scenarios run and 7 passed](testing.md).

Also runs in [n8n](n8n-edition.md).

I package the GHL side as a snapshot: [snapshot test](snapshot.md).

[Watch the walkthrough](https://www.loom.com/share/ca7e2a9d1ec64a2cac841242ffa83f64) ·
[Read real conversations](conversations.md)

## For developers

Lists and skip rules: [lists.py](../reactivation/lists.py). Daily batch and the quote-approved
stop: [release.py](../reactivation/release.py). Limits: the `reactivation` section of
[settings.yaml](../settings.yaml).
