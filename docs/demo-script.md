# Demo script

A 15–20 minute live walkthrough of ALC on the local k3d cluster. Each step says what to show, what to say and what to do if it does not work. Terms are as in [`GLOSSARY.md`](../GLOSSARY.md).

## Before the demo (15 minutes ahead)

1. `make status`: all pods `Running`, the migration Job `Completed`.
2. `make demo-scaling` so the Workers can scale to zero and back within minutes (floor 0, cooldown 60 s, scale-down window 30 s). Wait until `kubectl --context k3d-alc -n alc get deploy alc-worker` shows `0/0`.
3. Remove burst mail left from a rehearsal: "Remove burst mail" on the Architecture page (or `kubectl --context k3d-alc -n alc exec deploy/alc-scheduler -- python -m alc.devtools remove`).
4. Sign in at <http://localhost:8080> as `admin` (`make admin-password`). Open the Inbox, the Architecture page, the Feedback page and one Confirmed Conversation in separate tabs. On the Agent page check "Language-model cost": today's spend must be well below the daily limit (raise it under "Daily limit" if needed).
5. Pick a Conversation in "Waiting for Sender" for step 4 below. If there is none, send a New Order Request to the shared mailbox from an allowlisted test account (or use one from a rehearsal) at least 5 minutes ahead.

**Fallback for the whole demo:** if the cluster is not healthy, use the screenshots from the last scaling proof (`scaling-proof/scaling-proof-<timestamp>.md`) and walk through the pages of a rehearsal recording. Do not run `make down`/`make up` during the demo; it takes several minutes.

## 1. The problem (1 minute)

Say: Customers write free-text German mails to a shared mailbox. Someone has to work out what kind of request it is, which Customer and Location it is about, ask for missing details, confirm and type the order in. ALC does that for New Order Requests; people only look at the Order Drafts that were Handed to Human.

Show the Mermaid diagram in the `README.md` (rendered on GitHub): the mailbox is only read, order-creating requests are Stubbed, Agent Replies are Real but always go to an allowlisted address.

## 2. Inbox and categorisation (2 minutes)

Open **Inbox**. Point at the Category, the confidence and the Draft State columns, and the filters "Needs a person", "Waiting for Sender", "Confirmed".

Open one **Inbound Mail**: the mail text, its Category and the model's one-sentence reason.

Say: Categorisation is one language-model call per mail, at most 5 attempts; an Inbound Mail that still fails stays Unclassified and is counted on the Architecture page.

*Fallback:* if the Inbox is empty (fresh cluster, no mailbox credentials), say so and go straight to the Architecture page; the burst in step 5 fills the Inbox with "[Lasttest]" mail, marked as test mail.

## 3. A Conversation from start to Confirmed (3 minutes)

Open the Confirmed **Conversation**. Show the Order Draft fields (Customer, Location, service point, action, container, date), the timeline of Inbound Mails and Agent Replies, and the Stubbed Outbound Requests.

Open **Outbox**: each Agent Reply shows the intended and the actual (allowlisted) recipient; each Stubbed Outbound Request shows the payload that would have been sent.

Open **Agent** from the Conversation: "The path through the Order Draft loop" drawn live, and "Step by step" for this Conversation (Read the mail → Find the Customer → Collect the details → Send the summary → Wait for the Sender → Read the answer → Record the order) with its language-model cost. Say: the Step log never contains mail text.

Without a Conversation selected the Agent page shows **Language-model cost**: today against the daily limit, the last 14 days and the cost by purpose. Say: every model call is recorded with tokens and estimated cost; at the daily limit model calls pause, mail waits without losing an attempt, and work resumes the next day.

## 4. The Sender answers (2 minutes)

Open the Conversation that is "Waiting for Sender". With developer tools on, use **Simulate Sender reply** and type a confirmation ("Ja, passt so."). Within a few seconds the timeline shows the reply, the agent reads it, records the Stubbed requests and the Draft State becomes Confirmed.

Say: a real Sender reply is matched by the Thread token in its subject, `[ALC-…]`; mail content can never skip the confirmation or change the recipient.

*Fallback:* the Simulate reply uses the language model. If OpenAI is unavailable the draft is Handed to Human with the reason "the language model was unavailable"; show that instead, it is the designed behaviour. If Workers are at zero, the reply wakes one: that takes about 10–30 s, which is a good bridge into step 5.

## 5. Scaling under a burst (4 minutes)

Open **Architecture**. Show the live graph: one tile per running replica, the queue, the external systems with their state (OpenAI shows today's spend against the budget). With the demo values the Worker area says "Scaled to zero"; the "Worker scaling" strip shows running, wanted, floor, ceiling and waiting.

In "Send a burst of test mail" choose **50 test mails**; the confirmation says exactly what will happen; confirm with "Send 50 test mails". Read out the note: *Burst mail is categorised by a stand-in, not the language model* — it costs nothing and never starts a Conversation, sends a reply or records an Outbound Request.

Watch, without reloading (the page refreshes itself):

- the queue fills ("Starting for 50 waiting"), the dots on the queue edges speed up;
- within about 10–20 s KEDA asks for more Workers: "Scaling up: 1 of N replicas ready", new tiles appear as "Starting" and fade in;
- the strip's sparklines show waiting falling while running rises; at most 6 Workers ("At the ceiling of 6 with N waiting");
- the queue drains in roughly 1–2 minutes, then "Scaling down to …" and tiles leave as "Stopping".

Say: each Worker takes one mail at a time; claims in the database stop two Workers doing the same work; on shutdown a Worker finishes or hands back its mail, so scale-down loses nothing.

Back in the **Inbox**, the "[Lasttest]" mails show their stand-in Categories.

*Fallbacks:*
- No burst control on the page: developer tools are off (`config.devToolsEnabled`). Use the command line instead: `kubectl --context k3d-alc -n alc exec deploy/alc-scheduler -- python -m alc.devtools burst --count 50`.
- Workers do not start within a minute: check `kubectl --context k3d-alc -n alc get scaledobject,hpa`. KEDA's ScaledObject must be `READY True`. If the cluster runs the default values (floor 2), the demo still works: two Workers run from the start and more join.
- Show the recorded proof instead: `scaling-proof/scaling-proof-<timestamp>.md` from `make scaling-proof`, a table of queue depth and replicas every 5 s.

## 6. Knowledge and Feedback (4 minutes)

Open **Knowledge**: Knowledge Entries the agent consults (each shows whether it is searchable yet), and "Open Knowledge Proposals" to approve or reject. Say: knowledge lives only in the database, never in this public repository; the improvement skill can only propose, a person approves.

Open the Conversation from step 4 (or any Conversation) and choose **Mark as incorrect**. In "What was wrong?" pick the stage (e.g. order details), enter the right value, and save. The case appears on **Feedback** with "Being pseudonymised" and within seconds without it: a Worker has pseudonymised it. Open the case: "What the agent saw and did" shows the mail with names, addresses and numbers replaced by placeholders; "What the agent did and what would have been right" shows the correction.

Say: the mail is pseudonymised before it is stored, and a fail-closed check keeps nothing if anything recognisable is left; cases outlive the mail retention purge because they hold no personal data.

On Feedback choose **Run Benchmark…**; the confirmation states the number of model calls and that they count against today's budget. Progress shows "n of N cases"; the run's row shows its score, Regressions and cost.

*Fallbacks:*
- The case stays "Being pseudonymised": no Worker is running yet (with the demo values the job wakes one within about 10–30 s) or OpenAI is unavailable; show an older case instead.
- "Blocked" on a case is the designed fail-closed outcome; say so.
- The Benchmark stops with "Stopped: daily budget": that is the budget guard working; show the results so far.

## 7. Guardrails and the road ahead (2 minutes)

Say, pointing at the README sections:

- Remote systems are read-only except two Real writes: Agent Replies to an allowlist, and a Salesforce Case in the test org behind a switch that is off.
- Mail content is personal data: deleted 90 days after the Conversation's last activity (at most 180 days after it started), never in logs, never in this public repository.
- Every change passes the DSGVO/NIS2 compliance review before it reaches `main`.
- A Sender who does not answer gets one Reminder after 3 days; after 7 days the draft is Stalled and a Salesforce Case asks a person to follow up (Stubbed while its switch is off). With developer tools on, "Skip time" on a waiting Conversation shows this without waiting.
- Not built yet: Sender identity verification, single sign-on, a data processing agreement for the language model (see `docs/architecture.md`, "Deliberately not built yet").

## After the demo

1. "Remove burst mail" on the Architecture page, or `kubectl --context k3d-alc -n alc exec deploy/alc-scheduler -- python -m alc.devtools remove` (removes all burst mail; audited with the count only).
2. `make default-scaling` to restore the floor of 2 Workers.
