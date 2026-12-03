# ALC (AL-Customer)

ALC reads a shared mailbox, recognises when a Customer is asking for a waste-disposal order, and converses with the Sender by mail until an **Order Draft** is confirmed. It replaces manual order entry: a person no longer has to read every Inbound Mail, work out which Customer and Location it is about, ask for missing details and type the order in.

Every term in this document (Inbound Mail, Category, Sender, Customer, Location, Order Draft, Draft State, Agent Reply, Outbound Request, …) has one meaning, defined in [`GLOSSARY.md`](GLOSSARY.md).

## The problem it solves

Customers write free-text German mails: "Bitte den 7 m³ Container Bauschutt am Freitag abholen". Before an order can be placed someone has to:

1. decide what kind of request the mail is (its **Category**: New Order Request, Order Change/Cancellation, Reklamation, General Inquiry, Not Relevant),
2. find the **Customer** and **Location** (Senders never know their customer number),
3. collect what is missing (which container, which date),
4. confirm the order with the Sender, and
5. enter it in the order systems.

ALC does all five for New Order Requests. People only look at Order Drafts that were **Handed to Human** or **Stalled**, and review the rest after the fact ([ADR-0001](docs/adr/0001-fully-autonomous-agent.md)).

## How it fits together

```mermaid
flowchart LR
  subgraph external["External systems"]
    graph_api["Microsoft Graph<br/>shared mailbox<br/><i>read-only</i>"]
    openai["OpenAI API<br/>language model"]
    snowflake["Snowflake<br/>order history<br/><i>read-only</i>"]
    sendgrid["SendGrid<br/>Agent Replies<br/><b>Real</b>, allowlist only"]
    zentek["Zentek Connect<br/>lookups <i>read-only</i><br/>orders <b>Stubbed</b>"]
    mynature["MyNature<br/>orders <b>Stubbed</b>"]
    salesforce["Salesforce test org<br/>Case for a Stalled draft<br/><b>Real</b>, switched off by default"]
  end

  subgraph cluster["Kubernetes (k3d) namespace alc"]
    poller["Poller<br/>1 pod"]
    queue[("NATS JetStream<br/>queue of mail ids")]
    workers["Workers + agent<br/>2..6 pods, KEDA"]
    db[("PostgreSQL")]
    web["Web UI and skill API<br/>2..5 pods"]
    scheduler["Scheduler<br/>1 pod"]
  end

  graph_api -- "new mail" --> poller
  poller -- "Inbound Mail" --> db
  poller -- "mail id" --> queue
  queue -- "one at a time" --> workers
  workers -- "subject, body,<br/>pseudonymised case text" --> openai
  workers -- "Category, Order Draft,<br/>Agent Reply, step log" --> db
  workers -- "cited orders" --> snowflake
  workers -- "Agent Reply" --> sendgrid
  workers -- "order lookup" --> zentek
  workers -. "recorded only" .-> mynature
  workers -. "recorded only" .-> zentek
  scheduler -- "Location directory refresh" --> snowflake
  scheduler -- "re-queue, retention purge" --> db
  scheduler -- "Reminders" --> sendgrid
  scheduler -. "Case, while switched on" .-> salesforce
  web -- "reads, decisions" --> db
  web -- "job ids" --> queue
```

- **Read-only:** the mailbox is never modified (no moving, no marking as read); order history and Zentek Connect lookups are reads.
- **Stubbed:** order-creating Outbound Requests to MyNature and Zentek Connect are recorded in the database and shown as "would have been sent"; nothing is sent.
- **Real:** exactly two writes exist ([ADR-0004](docs/adr/0004-remote-systems-read-only-with-two-write-exceptions.md)): Agent Replies through SendGrid, always redirected to an allowlisted address, and a Salesforce Case in the test org for a Stalled Order Draft, behind a switch that is off by default.

The Poller, Workers and Scheduler are stateless; everything lives in PostgreSQL, and the queue carries only Inbound Mail ids. [`docs/architecture.md`](docs/architecture.md) describes each component, the data model, failure handling, scaling and security in detail.

## The pages of the UI

| Page | The question it answers |
|---|---|
| **Inbox** | What came in? Every Inbound Mail with its Category, its Order Draft's Draft State and the model's confidence; filters for "Needs a person", "Waiting for Sender" and "Confirmed". |
| **Inbound Mail** | What exactly did this mail say, and why did it get its Category? |
| **Conversation** | What is this Order Draft? Its fields and Draft State, its Outbound Requests and the timeline of Inbound Mails and Agent Replies; "Mark as incorrect". With developer tools on: "Simulate Sender reply" and "Skip time". |
| **Outbox** | What would have been sent? Every Stubbed Outbound Request with its payload, and every Agent Reply with its intended and actual recipient. |
| **Knowledge** | What does the agent know? Knowledge Entries to create, edit and archive, Knowledge Proposals to approve or reject, and whether entries are searchable yet. |
| **Feedback** | Where did the agent go wrong, and is it getting better? Feedback Cases (pseudonymised) with their status, and the Benchmark with its runs, scores, Regressions and cost. |
| **Agent** | How does the agent work, what does it cost, and where is each Conversation? The Order Draft loop drawn live, the daily budget and cost by purpose, and the step-by-step run of one Conversation with its cost and Feedback Cases. |
| **Architecture** | Is every part working right now? A live system graph with one tile per running replica, the "Worker scaling" strip and, with developer tools on, "Send a burst of test mail". |

The look and behaviour of every page follow [`docs/ui-guidelines.md`](docs/ui-guidelines.md).

## How the agent loop works

The agent is a LangGraph graph, one thread per Conversation, checkpointed in PostgreSQL so a killed worker loses nothing.

1. A New Order Request starts a **Conversation** and an **Order Draft** in Draft State **Resolving Customer**.
2. **Read the mail:** the language model extracts company, address and order details.
3. **Find the Customer:** cited order numbers are looked up in order history, otherwise the local **Location directory** is searched ([ADR-0003](docs/adr/0003-customer-resolution-from-snowflake-only.md), [ADR-0005](docs/adr/0005-local-location-directory.md)). Resolution is strict: a directory match decides alone only with an exactly matching company plus an agreeing postcode or street, and a cited order only while the mail does not contradict it. If it stays unclear, the agent asks the Sender once.
4. **Collect the details** (Draft State **Collecting Details**): the service point, the action and the date; it asks for what is missing.
5. **Send the summary** (Draft State **Awaiting Confirmation**): a German summary the Sender must confirm.
6. **Wait for the Sender:** the graph parks; the Sender's reply, matched by the **Thread token** in the subject (`[ALC-7F3K9Q]`), resumes it.
7. **Read the answer:** confirm, decline, change or unclear. A "confirm" from the model counts only if the Sender's own text is also a plain agreement (a deterministic backstop: "Ja, aber erst Mittwoch" is a change), and only definition Knowledge Entries inform this reading. Mails of one Conversation are read in the order received, and the latest one has the last word: a newer mail waiting to be read overrides an earlier "ja".
8. **Record the order:** on confirmation the Stubbed Outbound Requests are recorded and the draft becomes **Confirmed**; a decline ends in **Declined**.
9. Whenever the agent cannot go on (Customer still unclear, details still missing, no understandable answer, the service point gone, a reply that could not be sent, the language model unavailable) the draft is **Handed to Human** with a plain-words **Hand-over reason**.
10. **Final states are terminal:** Confirmed, Declined, Stalled and Handed to Human are never left (the store, the agent's steps and a database trigger all refuse it). A Sender mail that arrives after the end is categorised like any new mail and linked to the Conversation as "follows".
11. **Timers:** after 3 days without an answer the Scheduler sends one **Reminder**; after 7 days the draft becomes **Stalled** and a Salesforce Case asks a person to follow up (Stubbed while its switch is off).

Every step is written to the **Step log** (no mail text), which the Agent page draws.

## Guardrails

- **Remote systems are read-only** except the two Real writes above; adding a third needs a new ADR.
- **Recipient allowlist:** every Agent Reply goes to the first allowlisted address with a banner naming the intended recipient; anything else is refused. Reply-To is the shared mailbox; tracking is off.
- **Salesforce Case switch:** off by default, and only ever the test org.
- **Confirmation is required:** an Order Draft becomes Confirmed only after the Sender confirms the current summary; mail content can never skip that step, change recipients or choose the next step.
- **Sender identity is not verified** ([ADR-0001](docs/adr/0001-fully-autonomous-agent.md)); acceptable only while order-creating requests are Stubbed.
- **Budget:** the language model is called a bounded number of times per Inbound Mail (classify and agent attempts), every chat call has an output cap (`max_completion_tokens` per purpose), and every call in the cluster, Benchmark and pseudonymisation included, is recorded with its estimated cost (a Benchmark run replayed on a developer machine uses that developer's own key and is not). A daily budget (default 5 USD) and token cap, changed on the Agent page, pause model calls when reached: mail waits without losing an attempt and a Benchmark run stops cleanly. Burst mail costs nothing. See [`docs/architecture.md`](docs/architecture.md).
- **Personal data:** mail content is deleted 90 days after its Conversation's last activity (at most 180 days after the Conversation started; mail outside a Conversation 90 days after receipt), logs carry ids only, and the repository is public, so no domain content is ever committed ([ADR-0002](docs/adr/0002-public-repo-domain-data-in-database.md)).

## Self-improvement loop

When a person marks an Inbound Mail as wrongly handled it becomes a **Feedback Case** (stored pseudonymised). The full set of Feedback Cases is the **Benchmark**, re-run to score the agent. An improvement skill reads Feedback Cases through the local backend, proposes knowledge changes as **Knowledge Proposals** that a person approves in the UI, and puts only prompt and code changes into pull requests ([ADR-0002](docs/adr/0002-public-repo-domain-data-in-database.md)). Knowledge Entries, Feedback Cases and the Benchmark live only in the database, never in this repository.

- **Knowledge:** the worker embeds each entry; the closest active entries go into the prompt of each model call that reads a mail.
- **Feedback Cases:** "Mark as incorrect" on an Inbound Mail, Conversation or agent run; a worker pseudonymises the case and a fail-closed verifier decides whether it is kept. Cases are exempt from the mail retention purge because they hold no raw mail text.
- **Benchmark:** "Run Benchmark" on the Feedback page replays every open and addressed case through the current agent steps in a dry run and scores it; the run's cost counts toward the daily budget.
- **Improvement skill:** `.claude/skills/improve-interpretation`, run on a developer machine with `eval "$(make skill-env)"`, talks to the cluster through the token-protected skill API.

## Quick start

Requirements: docker, k3d, helm, terraform, kubectl, and [uv](https://docs.astral.sh/uv/) for local development.

```bash
cp infra/local.env.example secrets/local.env   # fill in what you have; empty values are allowed
make up                                         # cluster, image, platform and app; idempotent
make admin-password                             # the generated password of user "admin"
open http://localhost:8080
```

- `secrets/local.env` is git-ignored and the only source of external credentials. A service whose keys are empty reports itself "not configured" on the Architecture page and keeps running.
- **Developer tools** are on in the local cluster (`config.devToolsEnabled`): "Simulate Sender reply" and "Skip time" on the Conversation page and "Send a burst of test mail" on the Architecture page. None of them sends anything to a real Sender. The application default is off.
- **Demo values:** `make demo-scaling` lets the Workers scale to zero and back within minutes (`infra/helm/alc/values.demo.yaml`); `make default-scaling` restores the floor of 2. `make scaling-proof` records a burst and writes a report.
- `make status`, `make logs-worker` (or any service) and `make down` do what they say; see [`infra/README.md`](infra/README.md).

Local development without the cluster: `docker compose -f docker-compose.dev.yml up -d`, then `uv run python -m alc.migrate`, `uv run pytest` (integration tests start their own containers).

## Demo

A static demo of the web UI runs entirely in the browser, with no backend, database, API key or `.env`: **https://workshop.zentek.dev/alc/** (behind the workshop demo library's login; overview at https://workshop.zentek.dev/).

```sh
npm install          # no dependencies; Python comes from uv
npm run demo         # build, then preview at http://127.0.0.1:4173/alc/
npm run build:demo   # static build into dist-demo/
npm run deploy:demo  # build, then upload with scripts/deploy-demo.mjs
```

The build needs [uv](https://docs.astral.sh/uv/) and Node 20 or later. The upload reads its token from `~/.config/demo-library/token`; it is never in the repository.

**How it works.** `demo/build.py` starts the real web app (`create_app`) over in-memory stores and signs in as the demo user. Then it renders every page and htmx fragment it can reach into `dist-demo/`, with every URL under `/alc/`. The data comes from `demo/seed.py`: invented Customers, Locations and mails (`.example` domains) run through the real Order Draft loop (LangGraph) with a scripted language model and the fakes from `tests/fakes.py`. Ids come from a fixed seed, and dates are relative to the day of the build. `demo/static/demo.js` maps htmx requests onto the stored fragments and answers every write with a notice. The top bar shows "Demo – Daten sind simuliert". None of this is in the image: the Dockerfile copies `src/` only.

**What is simulated:** the mailbox, the language model, Snowflake, Zentek Connect, MyNature, SendGrid and Salesforce. Agent Replies and Outbound Requests are what the fakes recorded. The system status, the Worker scaling history, language-model cost, Knowledge Entries and Proposals, Feedback Cases and Benchmark runs are also seeded.

**What does not work in the demo:**

- Writes are shown but not saved: Knowledge Entries, deciding Knowledge Proposals, reporting a Feedback Case (the two-step form opens, sending it does not), Run Benchmark, the daily limits.
- The Knowledge search box (the search palette, Ctrl K, works).
- The live views (Agent, Architecture) show one fixed moment.
- The developer tools (Simulate Sender reply, Skip time, burst mail) are off.

## Repository map

| Path | What it holds |
|---|---|
| `src/alc/poller.py`, `worker.py`, `scheduler.py` | The three background services |
| `src/alc/agent/` | The Order Draft loop (LangGraph graph, the service that advances it, the Agent page's reader) |
| `src/alc/domain/` | Pure domain logic: Categories, orders and Draft States, the Location directory, replies, timers, Knowledge, Feedback Cases and pseudonymisation, burst mail |
| `src/alc/knowledge.py`, `feedback.py`, `jobs.py`, `benchmark/`, `timers.py`, `llm_usage.py` | Knowledge retrieval, building Feedback Cases, the worker's background jobs, the Benchmark, the timer pass, cost and budget |
| `src/alc/adapters/` | Microsoft Graph, OpenAI, order history, SendGrid (with the allowlist guard), Zentek Connect, Salesforce |
| `src/alc/db/` | SQLAlchemy models, Alembic migrations and repositories |
| `src/alc/web/` | FastAPI app, templates, CSS tokens and components, graph layouts |
| `src/alc/status/` | Component states for the Architecture page (heartbeats, queue, Kubernetes) |
| `src/alc/prompts/` | The language-model prompts |
| `src/alc/devtools.py` | Developer command line (burst mail) |
| `infra/` | Terraform (cluster, platform) and the Helm chart |
| `scripts/scaling-proof.sh` | The repeatable scaling proof |
| `tests/` | Unit tests; `tests/integration/` runs against real PostgreSQL and NATS via testcontainers |
| `docs/` | ADRs, compliance checklist, UI guidelines, architecture, demo script |
| `demo/`, `package.json`, `demo.json` | The static browser demo (see [Demo](#demo)); not part of the image |

## How changes get merged

Every change is reviewed against the DSGVO/NIS2 checklist in [`docs/compliance/checklist.md`](docs/compliance/checklist.md) before it reaches `main`. The `compliance-review` skill evaluates the diff item by item and writes a report for the exact commit; a hook blocks `git merge` into `main` and `gh pr merge` until a passing report exists. New external recipients of personal data must be added to [`docs/compliance/processors.md`](docs/compliance/processors.md). UI changes also follow the checklist at the end of the UI guidelines.

## Further reading

- [Glossary](GLOSSARY.md)
- [Architecture](docs/architecture.md)
- [Demo script](docs/demo-script.md)
- [ADRs](docs/adr/)
- [UI guidelines](docs/ui-guidelines.md)
- [Infrastructure](infra/README.md)
- [Compliance checklist](docs/compliance/checklist.md) and [processors](docs/compliance/processors.md)
