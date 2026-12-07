# GoHighLevel setup

GoHighLevel (GHL) holds the conversations. It receives the form, chat and email, runs the AI
agents, sends the replies and shows staff where every lead stands.

## Agents

| Agent | Type | Answers |
| ----- | ---- | ------- |
| Booking agent | Agent Studio | Form leads and email replies |
| Chat agent | Conversation AI | Website chat |
| Reactivation agent | Agent Studio | Replies from old quotes and past customers |

![The reactivation agent: started by a workflow, with six booking tools](images/agent-reactivation.png)

Which actions each may use is in [Connector and tools](connector-and-tools.md).

## Workflows

![The workflow list](images/workflow-list.png)

**A new form lead.** Create the pipeline card, check for gas or CO, otherwise run the agent and
email its answer.

![New form lead workflow](images/workflow-new-form-lead.png)

**A customer replies.** Stop if staff took over or the person said stop, check for gas or CO, then
send reactivation contacts to one agent and everyone else to the other.

![Customer replied workflow](images/workflow-customer-replied.png)

**The reactivation emails.** Three template emails, on day 0, day 4 and day 10. Any reply stops
them.

![Reactivation email sequence](images/workflow-reactivation-emails.png)

## Pipeline and dashboard

![Reactivation pipeline: Queued, Contacted, Talking, Booked](images/pipeline-reactivation.png)

_A booked visit is quote value back in play, not revenue. Only an approval in Jobber counts as won._

![Dashboard: open opportunities and their value](images/dashboard.png)

## What lands in Jobber

![Two advisor visits for old quotes on the Jobber schedule](images/jobber-advisor-visits.png)

## For developers

| Workflow | Trigger | Does |
| -------- | ------- | ---- |
| 01 New form lead | Form submitted | Opportunity, gas/CO branch, agent, email |
| 02 Customer replied | Email reply | Gates, gas/CO branch, route to an agent, email |
| 03 Nudges | Stage New or Talking | Follow-ups, only 8am to 8pm (left in draft in the demo account) |
| 04 Staff reply pauses AI | User replied | Tag `ai-paused` |
| 05 Hazard alert | Tag `emergency` | Safety message, staff notification |
| 06 Needs human | Tag `needs-human` | Stage and staff notification |
| 07 Stop | Tag `stop-requested` or do-not-disturb | DND on, stage Lost |
| 08 Reactivation emails | Tag `react-start` | The three-email sequence |
| 09 Reactivation stop | Reply, stop tag or DND | Removes the contact from 08 |

- **Control tags** (`ai-paused`, `needs-human`, `emergency`, `stop-requested`) are the handshake
  between staff, workflows and agents.
- **09 exists because** in testing, the sequence's own "Stop on response" setting ignored a reply
  added through the API.
- **Gas wording is checked in the workflow and again in the server.**
- Agent runs are billed, so the emails are fixed templates and only replies use AI.
