# GoHighLevel snapshot: the whole setup, reusable for any new client

**In short:** everything built inside GoHighLevel (GHL) for Summit Air (the two AI agents,
workflows, lead form, chat widget and pipeline) is packaged as one GHL snapshot. Loading it into
a fresh sub-account gives a new HVAC client the same lead-to-booking system in about
**24 minutes**, with four manual steps and **no code changes**.

## What a snapshot is

A snapshot is GHL's template feature. It copies the build of one sub-account (one client's
account inside an agency's GHL) so it can be loaded into another. I build and maintain
everything in one main account, then use the snapshot to roll it out to clients.

## How I tested it

I loaded the snapshot into a separate sub-account that held only sample data and sent a test
lead. The AI agent replied and booked the visit into Jobber end to end, without any code changes.

## What the snapshot copies

- **Two AI agents:** one answers new leads, one follows up old quotes.
- **Workflows:** the automations that start the agents and move each lead through the pipeline.
- **Lead form and landing page**, plus the **chat widget** for the website.
- **Pipelines, tags and custom fields:** where each lead's stage and details are tracked.

![The workflows after loading the snapshot](images/snapshot-workflows.png)

## What stays outside GHL: the booking server

The agents don't write to Jobber directly. They call a booking server, which only books a truly
open time inside the service area and refuses any message about a gas leak or carbon monoxide.
One server serves every client, so a new client only has to connect to it (step 1 below).

## Four manual steps per new client

Snapshots don't carry secrets or published status, so these are done by hand:

1. **Connect the booking server** and paste its secret key.
2. **Choose the tools** the agent is allowed to call on the booking server.
3. **Publish the AI agent.**
4. **Publish the workflows**, which arrive as drafts.

![The booking agent's tools in the new sub-account](images/snapshot-agent-tools.png)

## Shipping updates to every client

When I fix or improve something, I change it once in the main account, save a new snapshot
version and push it to the client sub-accounts. Every client gets the change without a rebuild.

## Checklist: is a new setup working?

Send a test lead and confirm all four:

1. **The agent replies** to the lead.

   ![The first reply](images/snapshot-first-reply.png)

2. **The lead gets a booking confirmation.**

   ![The confirmation](images/snapshot-confirmation.png)

3. **The lead moves to the Booked stage** in the pipeline.

   ![The lead in the Booked stage](images/snapshot-pipeline.png)

4. **The visit appears on the Jobber calendar.**

   ![The visit on the Jobber calendar](images/snapshot-jobber.png)
