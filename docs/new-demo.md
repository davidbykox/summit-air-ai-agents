# Building a demo for one client

A demo is one yaml file, `clients/<slug>.yaml`, plus a Retell agent and phone number made from it. It books into the same demo Jobber account as the Summit Air demo, so only the business facts change: the name, the service area, the hours and the services.

Use a lowercase slug with hyphens, such as `hudson-heating`. Summit Air itself is `settings.yaml`; the slug `summit-air` is reserved.

## Steps

1. **Find the client's pages.** Search the client's name and town, then open its homepage, services page and contact page from the search results.
2. **Copy the template.** `cp settings.yaml clients/<slug>.yaml`.
3. **Fill in only what those pages say.**
   - `company`: the name as the client writes it. `spoken_name`: the short form the agent says aloud, such as "Hudson Heating".
   - `service_zips`: from the service-area page. If it lists only towns, look up each town's ZIP codes and say so in a comment above the list.
   - `hours`: the opening hours. A day that is not listed is closed. Keep every time in quotes, and keep `emergency_slots` inside the hours.
   - `visit_types`: map the client's services to `repair`, `tune_up`, `emergency` and `estimate`. Keep `reconfirm`.
   - Leave `diagnostic_fee` at Summit Air's $89 and add a comment saying it is a placeholder, not the client's price.
   - Leave `staff`, `hazard_terms`, the safety messages and everything under `reactivation` as they are.
   - Leave `demo_number` out: the deploy buys the number.
   - Never fill in a fact the pages do not state. A fact you cannot find stays at Summit Air's value, with a comment.
4. **Check the file.** `uv run python -m booking_core.settings clients/<slug>.yaml` prints `ok`, or names the first problem and exits with 1.
5. **Build the prompt.** `make prompt AGENT=voice CLIENT=<slug>` prints it. Read it once: the client's name should appear and "Summit" should not.
6. **Open a pull request** titled `demo: <slug>`. CI will fail until the file has a `demo_number`: the server refuses a client file without one, so do not merge yet.
7. **Buy the number on the branch.** `gh workflow run deploy-demo.yml --ref demo/<slug-branch> -f slug=<slug> -f buy_number=true`. The workflow creates the Retell agent and number, commits the number to that branch, and deploys the server. Then CI passes and the pull request can merge. A rerun without `buy_number` only refreshes the prompt.
8. **Test it by phone.** Call the number, ask for a repair in one of the client's ZIP codes, and check that the agent says the client's name and offers times inside its hours.

## How a call finds its client

Retell asks the server about each call before the agent starts. The reply to that request includes the number that was dialled, and the server keeps which client it belongs to for an hour. Every booking tool call carries the call's id, so each one is answered with that client's ZIP codes, hours and visit rules. A call the server did not see ring is answered as Summit Air.

## The dispatch board

There is one public board, Summit Air's. A visit booked through any client's line appears on it, drawn on Summit Air's hours. Demos do not get their own board. A visit outside Summit Air's hours still draws, on top of the grey. The grid only shows 8am to 6pm, so keep a client's `hours` inside that window or its visits will not show.

## Taking a demo down

Delete `clients/<slug>.yaml` in a pull request and release the number in Retell. The server then answers calls to that number as Summit Air.
