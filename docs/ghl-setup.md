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

This is the reactivation agent's setup screen. It only runs when a workflow calls it ("Invoked From a Workflow"), and it has six booking tools so it can book a visit itself instead of only chatting.

Which actions each may use is in [Connector and tools](connector-and-tools.md).

## Workflows

![The workflow list](images/workflow-list.png)

Every automation in GoHighLevel is listed here. Each row shows whether it is live (Published) or still switched off (Draft), and how many contacts it has handled. Workflow 03, Nudges, is a Draft on purpose in the demo account.

**A new form lead.** Create the pipeline card, check for gas or CO, otherwise run the agent and
email its answer.

![New form lead workflow](images/workflow-new-form-lead.png)

This is what happens when someone fills in the website form. It creates a card in the pipeline, then checks the message for gas or carbon monoxide words. If it finds them, it tags the lead as an emergency and stops, so the AI never replies to a safety problem. Otherwise the agent writes a reply and it is emailed.

**A customer replies.** Stop if staff took over or the person said stop, check for gas or CO, then
send reactivation contacts to one agent and everyone else to the other.

![Customer replied workflow](images/workflow-customer-replied.png)

This is what happens when a customer answers an email. It first checks whether staff took over or the person asked to stop, and ends if so. Then it runs the same gas and CO safety check. After that it sorts the customer: reactivation contacts go to the reactivation agent, everyone else goes to the booking agent, and the agent's answer is sent back.

**The reactivation emails.** Three template emails, on day 0, day 4 and day 10. Any reply stops
them.

![Reactivation email sequence](images/workflow-reactivation-emails.png)

This is the three-email follow-up for old contacts. There are two lanes: people with an old quote on the left and past customers on the right. Each lane sends email 1 straight away and updates the pipeline, waits 4 days for email 2, then 6 more days for email 3. The emails are fixed templates, so they cost nothing in AI runs.

## Pipeline and dashboard

![Reactivation pipeline: Queued, Contacted, Talking, Booked](images/pipeline-reactivation.png)

This is the Reactivation pipeline, a board with one column per stage: Queued, Contacted, Talking and Booked. Each card is a person with a dollar value. In the demo account, 74 contacts are waiting in Queued, 3 have been emailed, nobody is mid-conversation, and 2 are booked.

_A booked visit is quote value back in play, not revenue. Only an approval in Jobber counts as won._

![Dashboard: open opportunities and their value](images/dashboard.png)

The dashboard shows the same data as three charts: how many opportunities are open, their total value, and the conversion rate. Conversion and won revenue stay at 0 here because a booked visit does not count as a win. A deal is only won once the customer approves the quote in Jobber.

## What lands in Jobber

![Two advisor visits for old quotes on the Jobber schedule](images/jobber-advisor-visits.png)

This is the Jobber schedule, the app the technicians use. It shows two "Reconfirm" visits at 8 AM, on Monday and Tuesday. These are the visits the AI booked for old quotes, so this is where a conversation turns into a real appointment.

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
