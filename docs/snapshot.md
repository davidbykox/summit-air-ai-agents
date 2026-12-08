# GoHighLevel snapshot

I package the GHL side as a snapshot.

The whole setup was saved as one GoHighLevel snapshot and loaded into another
sub-account that held only sample data. A test lead there was then booked into Jobber, with no
code changes.

Setting up a new client takes about 24 minutes.

## What came over

Workflows, both AI agents, the lead form and page, the chat widget, pipelines, tags and custom
fields.

![The copied workflows](images/snapshot-workflows.png)

## Booking server

All clients use one booking server. A new client only needs to connect to it (step 1 below).

## What is done by hand

1. Connect the booking server and enter its secret.
2. Tick the tools the agent may use.
3. Publish the agent.
4. Publish the workflows that arrive as drafts.

![The booking agent in the copy](images/snapshot-agent-tools.png)

## Updates

When I fix or improve something, I change it in the main account, save a new snapshot and push it to the client sub-accounts.

## A lead booked in the copy

To check a new setup, send a test lead and look for the four things below.

![The first reply](images/snapshot-first-reply.png)

![The confirmation](images/snapshot-confirmation.png)

![The lead in the Booked stage](images/snapshot-pipeline.png)

![The visit on the Jobber calendar](images/snapshot-jobber.png)
