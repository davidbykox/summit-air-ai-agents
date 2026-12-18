# The AI phone receptionist

You can call a made-up heating and cooling company, Summit Air HVAC, and an AI answers. It asks what is wrong, finds a time that is really free in Jobber (the company's job software), and books the visit while you are still on the line. A few seconds later your visit appears on a small calendar on the web page.

**Try it:** open the [demo page](https://davidbykox.github.io/summit-air-ai-agents/) and call the number on it. Summit Air is not a real business, so use any name and a made-up street.

![The demo page: the phone number, things to say, and a safety note](images/voice-page-top.jpg)

## What a call sounds like

The AI always opens by saying it is a demo line answered by an AI, and that the call may be recorded. Then it works through the same steps a human receptionist would.

| You say | The AI does |
| ------- | ----------- |
| "My AC stopped working." | Asks for the street and the ZIP code, then repeats them back and waits for a yes. |
| A ZIP code in the service area | Offers two times that are free in Jobber. |
| "Can you do Tuesday after 3?" | Checks that exact time again, and offers it or the closest free ones. |
| Picks a time | Asks for your name and phone number, books the visit, and reads back the day, time and address. |
| "Can I reschedule my visit to Thursday?" | Finds free times for that kind of visit, moves the booked visit to the one you pick, and says it moved from the old time to the new one. |
| "Can you cancel my visit?" | Reads the visit back, and cancels it only after you say yes. It says it is cancelled only once the server has removed it from Jobber, and the block leaves the board. |
| "Who am I? Am I booked?" | Knows you from caller ID, not from a number you say. Greets you by first name and reads back your upcoming visits, with the problem you described when you booked on the phone. If the number is hidden or has not booked here, it says it cannot tell who is calling. |
| A ZIP code outside the area | Says politely that it does not cover that area, and takes a message. Nothing is booked. |
| "How much is it?" | Says the diagnostic fee or the tune-up price, and no other number. |
| "I smell gas." | Tells you to leave the house and call the gas company or 911, then ends the call. It books nothing, even if you then ask for something else. |

Before it hangs up it says one more thing: who built the demo.

## Watch it land on the board

The page has a small dispatch board: seven days, with the hours of the working day. When a call books a visit, a block appears at that time. The page asks the server for the list every 15 seconds, so you do not need to refresh.

![The dispatch board showing an emergency repair booked from a test call](images/voice-page-board.jpg)

The board shows the kind of visit and the time, and under it a short line of what the AI understood, such as "Furnace blowing cold air". That line is shown only if it passes a filter in code: anything with digits, an email, a link, a street, a rude or odd word, or a name-like capital word is replaced by a plain notice. It never shows a name, a phone number or an address, because anyone on the internet can open the page. A visit that is moved keeps its place on the board: the block jumps to the new time, flashes, shows a "Moved" tag, and a dashed outline marks where it was. A booking disappears from the board, and from Jobber, 24 hours after it was made.

## How it works

```mermaid
flowchart LR
    P[Caller] -->|phone call| V[Voice platform<br/>Retell AI<br/>listens and speaks]
    V <-->|six tools| S[This server<br/>enforces the rules]
    S <-->|Jobber API| J[(Jobber<br/>calendar and clients)]
    S -->|label, time and a safe issue line| F[Public calendar feed]
    F --> B[Dispatch board<br/>on the web page]
```

There are four pieces, and each does one job.

1. **The voice platform** answers the phone number, turns your speech into text, lets the AI decide what to say, and turns the reply back into speech. This demo uses Retell AI.
2. **The AI** is told how to behave in a written prompt ([the prompts page shows the others](prompts.md)). It cannot touch the calendar. All it can do is ask the server to do six things: check the ZIP code, find open times, create or find the caller as a client, book a repair or tune-up, book an estimate, and move a visit it booked.
3. **The server** is the same Python program that runs the other demos. It checks every request against the rules before it writes to Jobber.
4. **The web page** is one static file on GitHub Pages. Its board reads a public feed from the server.

The idea that runs through all three demos is the same: **the AI decides what to say, and the server decides what is allowed.** An AI can be talked out of an instruction, so the rules that matter are ordinary code with tests.

## The rules the server enforces

- **Only really free times.** The server asks Jobber again just before booking. A time that was taken a moment ago is refused, and the AI is handed other free times.
- **Only the service area.** The ten ZIP codes are in `settings.yaml`, not in the prompt.
- **The right visit length.** A repair takes 90 minutes, a tune-up 60, an emergency 120, and an estimate 120 with a different person.
- **No gas or carbon monoxide bookings.** If the problem text mentions gas or CO, the booking is refused in code, whatever the AI said.
- **No double bookings.** Asking twice, or two callers at once, never books the same time twice, and a returning caller is not added as a second client.
- **No made-up prices.** The AI may say only the diagnostic fee and the tune-up price from the settings file. It has no tool that can change a price.
- **No texts or emails.** The booking is confirmed out loud only, and clients are created without an email, so Jobber has nothing to send to.

[Every rule, where it lives and the test that proves it](guardrails.md).

## Rescheduling a visit

Rescheduling (moving) a visit works from the phone number that booked it. The server keeps only a keyed hash of the number, never the number. Caller ID can be faked, so anyone who fakes your number could move your demo visit; a real business would add a check, such as a code sent by text.

The rules are in code: the same kind of visit, a time still in the future, at most 2 moves per booking, nothing within an hour of the start, and every check a new booking gets (a really free time, the right person, emergency cover). The new visit is made first and the old one removed after, so a failure never leaves the caller with none. If the removal fails, an hourly clean-up retries it. There is no cancel.

## Keeping a public phone number safe

A number on a public page invites strangers, bots and long calls, so the line has limits.

| Limit | Value |
| ----- | ----- |
| Longest call | 5 minutes |
| Calls from one phone number | 3 in 24 hours |
| Calls in total | 40 in 24 hours |
| Spending | A monthly budget set on the voice platform |

The two call limits are enforced by the server. Each time someone dials in, the voice platform asks the server whether to let the call through, and the server can answer "reject" before the AI starts. The server remembers callers only as a scrambled code (a keyed hash) and forgets them after 24 hours, so no phone number is stored. For the first hour of a call it also links the call's ID to that code, so a caller who rings back can move or cancel their visit, or ask who they are; a retry of the same call counts once.

## What it does not do

- It does not send a text or an email, and it does not call anyone back.
- It can reschedule or cancel a visit you booked, from the same phone number, and say who you are and what you are booked for. It uses only your first name, never your last name, address or phone number. It changes nothing booked another way, and not a visit that is about to start.
- It does not take payment or quote a price other than the two above.
- It books into a Jobber test account, not a real company's calendar.

## Tested

Six real test calls were made: a booking, a repeat caller who asked for a named time, an out-of-area ZIP, price questions, a gas call that then asked for a booking, and a call left open to hit the length limit. All behaved as described above. The rules themselves are covered by automated tests that never call the network ([testing](testing.md)).
