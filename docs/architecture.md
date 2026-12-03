# ALC architecture

What ALC consists of, what each part is responsible for, where data lives, how a message moves and what happens when something fails. Terms are defined in [`GLOSSARY.md`](../GLOSSARY.md); decisions are in [`docs/adr/`](adr/); the cluster itself is described in [`infra/README.md`](../infra/README.md).

## Components and responsibilities

| Component | Runs as | Responsible for |
|---|---|---|
| **Poller** (`alc.poller`) | 1 pod, `Recreate` | Every 60 s reads new mail from the shared mailbox through Microsoft Graph (read-only, a lookback of 3 days), stores each new one as an Inbound Mail (de-duplicated by its internet message id), and publishes its id to the queue. Ignores mail from ALC's own sender address (loop prevention). Never modifies the mailbox. |
| **Queue** (NATS JetStream) | 1 pod, file store | Stream `ALC`: durable pull consumer `worker` for Inbound Mail ids (`alc.mail.inbound`) and `jobs` for background jobs (`alc.job.feedback`, `alc.job.benchmark`). Carries ids only, never mail content. Work-queue retention, explicit acks. |
| **Worker** (`alc.worker`) | 2..6 pods, scaled by KEDA | Takes one mail id at a time. A reply whose subject carries a known Thread token is attached to its Conversation and handed to the agent; any other mail gets its Category from the language model; a New Order Request starts a Conversation and the agent's first run. Burst mail from the developer tool is categorised by a stand-in and goes no further. Also runs the background jobs: pseudonymising Feedback Cases, Benchmark runs, and embedding new Knowledge Entry versions. |
| **Agent** (`alc.agent`, inside the Worker) | | The Order Draft loop as a LangGraph graph, one thread per Conversation: read the mail, find the Customer, collect the details, send the summary, wait for the Sender, read the answer, record the order. Writes Draft State changes, Agent Replies, Outbound Requests and the Step log. |
| **Scheduler** (`alc.scheduler`) | 1 pod, `Recreate` | Every 2 min re-queues work nobody is doing (the sweep). Every few minutes: the timer pass (Reminders, Stalled, Salesforce Cases). Daily: the retention purge. Every 6 h: refreshes the Location directory from order history. Every 10 s: records a scaling sample (queue depth, running Workers). |
| **Web** (`alc.web`) | 2..5 pods, HPA on CPU | The UI (Inbox, Inbound Mail, Conversation, Outbox, Knowledge, Feedback, Agent, Architecture), the skill API, sign-in, health probes. Reads the database; writes what a person decides (settings, Knowledge Entries and Proposals, Feedback Cases); reads Deployment replica counts from the Kubernetes API; publishes ids to the queue for jobs and the developer tools. Has no model access. |
| **Migrate** (`alc.migrate`) | Helm pre-install/pre-upgrade Job | Applies Alembic migrations, creates the LangGraph checkpoint tables, seeds the admin account. |
| **PostgreSQL** | 1 pod, StatefulSet | All state. |
| **KEDA** | namespace `keda` | Scales the Workers on the lag of the consumers `worker` and `jobs`. |

External systems, and what ALC may do with each, are listed in [`docs/compliance/processors.md`](compliance/processors.md): Microsoft Graph (read), OpenAI API (request/response), Snowflake order history (read), SendGrid (Real write, allowlist), Salesforce test org (Real write, switched off), MyNature (Stubbed), Zentek Connect (read; its order request Stubbed).

Each service reports a heartbeat (`component_status`) every 10 s; calls to external systems update that system's row. The Architecture page derives every tile from these rows, the queue depth and the Kubernetes replica counts (`alc.status`).

## Data model

All tables are in PostgreSQL and change only through Alembic migrations (`src/alc/db/migrations`).

| Table | Holds | Personal data | Deleted |
|---|---|---|---|
| `inbound_mail` | Each Inbound Mail: subject, body text, Sender name and address, received time, Category with confidence and reason, classify and agent attempt counters and claims, its Conversation, flags `simulated` and `load_test` | **Yes**: mail content, Sender name and address | 90 days after receipt (`RETENTION_DAYS`) when outside a Conversation, otherwise with its Conversation |
| `conversation` | Thread token, created and last activity time | No | 90 days after its last activity (`RETENTION_DAYS`), and at the latest 180 days after it started (`CONVERSATION_MAX_AGE_DAYS`), with everything below |
| `order_draft` | One per Conversation: Draft State, Customer and Location (name, address, ids), service point, action, container, waste type, quantity, date, round counters, Hand-over reason. A database trigger refuses any change to a draft in a final Draft State (its state and every field) | Business data (`notes` is no longer written) | With its Conversation |
| `agent_reply` | Each Agent Reply: kind, intended and actual recipient, subject, body, delivery state, provider message id | **Yes**: recipient addresses, reply text | With its Conversation |
| `outbound_request` | Each Stubbed request: target, mode, payload (Customer number, Location and service point ids, order positions) | Business data | With its Conversation |
| `agent_step` | The Step log: node, times, trigger, next node and a snapshot of the draft's structured fields; never mail text | No mail text | With its Conversation |
| `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` | LangGraph state per Conversation thread | Extracted order details | With its Conversation (purge deletes the thread, and any thread whose Conversation is gone) |
| `directory_entry`, `directory_scan_state` | The Location directory: Customer, Location address, service point, container, waste type, Disposer, last order ([ADR-0005](adr/0005-local-location-directory.md)); the refresh cursor | Business data and Location addresses; contact persons, phones and e-mail addresses are dropped at import | Entries unseen for 13 months |
| `app_user` | UI accounts: username, argon2 password hash | Username | By hand |
| `login_attempt` | Failed sign-ins for throttling, as keyed hashes of username or IP | No (HMAC only) | After 1 day |
| `audit_log` | Who did what when: actor, action, subject id, small detail (ids and counts) | Actor usernames | After 400 days |
| `component_status` | Heartbeats and last-call state per component and instance | No | Rows untouched for 1 day |
| `scaling_sample` | Every 10 s: queue depth and running Workers | No | After 24 hours |
| `llm_usage` | One row per language-model call: time, purpose, model, tokens, estimated cost, outcome, and the Conversation, Inbound Mail and agent step it served; no prompt or response text | No (ids only; the references become empty when the mail or Conversation is purged) | 400 days: it is the cost record |
| `app_setting` | Settings changed in the UI (daily budget, token cap, shared embedding back-off), who changed them and when | Username | Overwritten on change; every change is in `audit_log` |
| `knowledge_entry`, `knowledge_entry_version` | Knowledge Entries (title, text, kind, what they apply to, status, embedding) and every state each one had | Business rules; a person may write a name into one, so entries are reviewed when approved | By hand (archived in the UI); versions with their entry |
| `knowledge_proposal` | Suggested new or changed Knowledge Entries, with rationale, source and the decision | As above | By hand; with its entry |
| `knowledge_use` | Which entry versions went into which language-model call (ids only) | No | With its Inbound Mail |
| `conversation_candidate` | The Customers and Locations the agent saw for a Conversation (directory ids and the search used), for building Feedback Cases | Business data | With its Conversation |
| `feedback_case` | A Feedback Case: stage, what was wrong, the correction, status, and the **pseudonymised** record (input mail, what the agent did, what was expected, candidate entries, Knowledge used, prompt version); references to its Inbound Mail and Conversation | Pseudonymised only (checklist A4); a case that fails the verifier is `blocked` and keeps no text | **Exempt from the 90-day purge** (checklist "Retention"): kept as the Benchmark; the purge empties its references (`ON DELETE SET NULL`). Dismissed by a person in the UI with a reason from a fixed list (no free text). A case still waiting for pseudonymisation after 24 hours is `blocked` and its raw input cleared, by the Worker or else by the daily purge |
| `benchmark_run`, `benchmark_result` | Benchmark runs (who, when, mode, state, knowledge snapshot, totals, progress, estimated cost) and each case's pass/fail with the field-level detail | No (pseudonymised values in the detail) | Kept with the Benchmark; results with their run or case |

A Sender's data stays findable and deletable because every table that holds it references the Inbound Mail or Conversation it came from (checklist A6).

## Message flow

1. The Poller stores a new Inbound Mail and publishes its id with a de-duplication id (`<mail id>:<attempts>`); JetStream drops a second publish of the same id within 2 minutes.
2. A Worker pulls one message. If the mail is burst mail it is claimed, categorised by the stand-in and acked. If the subject carries a known Thread token the mail is attached to that Conversation and the agent resumes the parked graph. Otherwise the Worker **claims** the mail (one row update that also counts the attempt) and asks the language model for its Category.
3. The Category and an audit row are stored in one transaction; then the message is acked. A New Order Request received within 7 days starts a Conversation and the agent's first run.
4. The agent runs under a per-Conversation advisory lock, after **claiming** the mail for the Order Draft loop (its own counter and claim). It runs until it parks at "Wait for the Sender" or reaches an end state, then marks the mail handled. Mails of one Conversation are taken in the order received (a later one waits while an earlier one is pending), and the latest has the last word: an answer is not acted on while a newer Sender mail waits to be read. A final Draft State is never left; a reply the graph never took in before the draft ended is detached and categorised like a new mail that follows the Conversation.

### Failure handling

- **Claims** make work at-most-once per attempt. Two Workers never classify the same mail: the claim is one `UPDATE … WHERE unclaimed or claim older than 3 min`. A mail gets at most `CLASSIFY_MAX_ATTEMPTS` (5) language-model calls however often its id is delivered, and at most `AGENT_MAX_ATTEMPTS` (5) agent runs; after the last the mail is left Unclassified (counted on the OpenAI tile) or the draft is Handed to Human ("the language model was unavailable").
- **Retries:** a failed call releases the claim and naks the message with a growing delay (10, 30, 60, 120 s). A handler exception naks with the same delays; JetStream delivers a message at most 5 times (`max_deliver`) and redelivers an unacknowledged one after 180 s (`ack_wait`).
- **The sweep:** every 2 minutes the Scheduler republishes Unclassified mails nobody holds a claim on, agent work not handled yet, and New Order Requests without a Conversation. So a lost message (publish failure, `max_deliver` reached, a killed Worker) is retried within the attempt limits. It never relies on JetStream's 2-minute duplicate window: a mail younger than 3 minutes is still on its first trip, and a claim given back for a redelivery (or left by a killed Worker) counts as lost only 2 minutes after it expired, so the sweep does not add a second message beside one JetStream is about to redeliver. Burst mail never starts a Conversation, so the sweep leaves it out of that last group.
- **Idempotency:** at most one Agent Reply of each kind per Inbound Mail (unique index) and one Outbound Request per Order Draft and target. A reply is recorded as `sending` before it is sent; after a crash between the two it becomes `unconfirmed` and is never sent again. LangGraph checkpoints let a run that stopped between steps finish from where it was.
- **Shutdown:** on SIGTERM a Worker reports "Stopping", lets the message in hand finish for up to 25 s, otherwise cancels it, gives a classification claim back at once and hands the message back for immediate redelivery as a fresh copy (so a hand-back never uses up one of its 5 deliveries; a nak if the copy cannot be published). A cancelled agent run keeps its claim until it expires (5 min) and is picked up by the sweep 2 minutes later from its last checkpoint. The pod has 60 s (`worker.terminationGracePeriodSeconds`) for this. A Worker killed outright is covered by `ack_wait` and the sweep.
- **Unavailable systems** are reported on the Architecture page (an offline or degraded tile with a short reason) and logged as events; a service whose credentials are missing reports "not configured" and keeps running. A configuration ALC refuses to use (an `OPENAI_BASE_URL` or Zentek Connect URL without https, a SendGrid allowlist or sender address that refuses every reply) shows the tile degraded with the reason; the Worker reports it again every hour and the Scheduler on every timer pass, so it does not expire with the day-old status rows (`alc.status.refusals`).

## Scaling model

- **Workers** scale on the queue: KEDA's `nats-jetstream` scaler reads the lag (pending plus unacknowledged) of consumer `worker` every 10 s and asks for one replica per 5 (`lagThreshold`), between the floor `worker.minReplicas` (2, the owner's choice) and the ceiling `worker.maxReplicas` (6). Workers above the floor leave after the HPA's scale-down window (300 s); with a floor of 0 the last leaves after `cooldownPeriod` (120 s), and the first pending message wakes one again. `values.demo.yaml` (`make demo-scaling`) sets floor 0, cooldown 60 s and a 30 s window for the demo.
- A second trigger on consumer `jobs` (activation at any lag) wakes a Worker for a queued Feedback Case or Benchmark run even at a floor of 0. A job's message stays unacknowledged with progress heartbeats while it runs, so a running Benchmark keeps its Worker; a Worker stopped mid-job hands the message back and the work with it (the run goes back to queued, the case's claim is freed, neither counting an attempt). A Benchmark message whose run must wait for another run is handed back with a 30 s delay, not acknowledged. The `jobs` consumer has no delivery limit; the attempt counters in the database (3 per case, 3 claims per run that end without a word) bound a job that keeps failing. A running run sends a heartbeat every 30 s and every write carries its claim, so a Worker whose run was taken over stops writing to it.
- Workers are stateless and every message is independent, so any number can run; the claims above keep them from doing the same work twice.
- **Web** scales on CPU (2..5). **Poller** and **Scheduler** are singletons (`Recreate`), because two pollers would only duplicate reads and two schedulers would duplicate the sweep and the refresh.
- The Architecture page shows scaling as it happens: the "Worker scaling" strip (running, wanted, floor, ceiling, waiting, and 10-minute sparklines from the Scheduler's samples), one tile per Worker with "Starting" and "Stopping" states, and faster dots on the queue edges under a backlog.
- **The proof:** `make scaling-proof` (`scripts/scaling-proof.sh`) sends a burst of synthetic test mail and records the scale-up, drain and return to the floor. Burst mail is categorised by a stand-in that pauses 2–4 s instead of calling the language model, so a burst costs nothing and starts no Conversation.

## Security model

- **Secrets per component.** `secrets/local.env` (git-ignored) is the only source of external credentials. Terraform turns it, plus generated values (session secret, admin and database passwords), into one Kubernetes Secret, and each Deployment receives only the keys it needs, by name: the web only the session secret, the Poller only the mailbox credentials, the Worker the model, SendGrid, order-history and Zentek Connect credentials, the Scheduler the order-history credentials (Location directory refresh), the SendGrid credentials (Reminders) and the Salesforce credentials (Cases for Stalled drafts), the migration only the admin account (full list below). The database password is substituted into `DATABASE_URL` in the pod spec and never appears in a manifest.
- **Network policy.** Default deny for ingress and egress in namespace `alc`. Allowed: DNS; ALC services to PostgreSQL, and all but the migration to NATS; Poller, Worker and Scheduler out on TCP 443 to addresses outside the cluster; traefik to the web; the web to the Kubernetes API; the `keda` namespace to NATS monitoring. The web and the migration get no external egress.
- **RBAC.** The web's service account may only `get` the four named ALC Deployments. Every other pod runs without a service-account token.
- **Pods** run as a non-root UID with a read-only root filesystem, no capabilities, no privilege escalation and seccomp `RuntimeDefault`.
- **UI.** Every page except the health probes requires a signed-in session: argon2 password hashes, a signed session cookie (HttpOnly, SameSite=Lax) with an absolute 8-hour lifetime, CSRF tokens on every form, a login throttle, and audit rows for sign-ins and every developer-tool action. A strict Content-Security-Policy allows only the app's own scripts, styles and fonts (no inline scripts or styles), plus `frame-ancestors 'none'`, `nosniff` and `no-store`.
- **Mail content is untrusted:** rendered escaped, never interpolated into SQL, and never able to change recipients, skip the confirmation or choose the agent's next step. Logs carry identifiers only.
- **Outbound guards:** the SendGrid adapter redirects every reply to the first allowlisted address and refuses when the allowlist or sender address is missing; order-creating requests are Stubbed ([ADR-0004](adr/0004-remote-systems-read-only-with-two-write-exceptions.md)).
- **No tracing or access log leaves a pod:** `LANGSMITH_TRACING=false` is set for every ALC container, and the web runs uvicorn with `--no-access-log` (request lines carry query strings such as search terms).

### Secret keys per component

The keys of `alc-secrets` each container receives (`secretKeys` in `infra/helm/alc/values.yaml`; `tests/test_infra.py` checks this table against the rendered chart). Optional keys may be empty; the service then reports itself "not configured".

| Component | Secret keys |
|---|---|
| **Web** | `POSTGRES_PASSWORD`, `SESSION_SECRET`, `SKILL_API_TOKEN` (optional) |
| **Poller** | `POSTGRES_PASSWORD`; optional: `GRAPH_MAILBOX`, `GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID`, `GRAPH_CLIENT_SECRET`, `MAIL_FROM` (loop prevention) |
| **Worker** | `POSTGRES_PASSWORD`; optional: `OPENAI_API_KEY`, `OPENAI_ORG`, `OPENAI_PROJECT`, `OPENAI_MODEL`, `OPENAI_BASE_URL`, `SENDGRID_API_KEY`, `MAIL_FROM`, `MAIL_ALLOWLIST`, `GRAPH_MAILBOX` (Reply-To), `SNOWFLAKE_API_URL`, `SNOWFLAKE_API_KEY`, `ZENTEK_CONNECT_API_URL`, `ZENTEK_CONNECT_API_USERNAME`, `ZENTEK_CONNECT_API_PASSWORD` |
| **Scheduler** | `POSTGRES_PASSWORD`; optional: `SNOWFLAKE_API_URL`, `SNOWFLAKE_API_KEY`, `SENDGRID_API_KEY`, `MAIL_FROM`, `MAIL_ALLOWLIST`, `GRAPH_MAILBOX` (Reply-To), `SALESFORCE_CASE_ENABLED`, `SALESFORCE_URL`, `SALESFORCE_CLIENT_ID`, `SALESFORCE_CLIENT_SECRET` |
| **Migrate** | `POSTGRES_PASSWORD`, `ADMIN_USERNAME`, `ADMIN_PASSWORD` |

## Deliberately not built yet

From the compliance checklist's known open items:

- **Sender identity is not verified** ([ADR-0001](adr/0001-fully-autonomous-agent.md)); must be solved before any order-creating Outbound Request becomes Real.
- **The language-model provider receives mail content;** a data processing agreement and a region decision are needed before real Customer mail is processed.
- **Local accounts only;** single sign-on is required before any non-local deployment.
- **Sessions cannot be revoked** before they expire (signed cookies, no server-side store); only rotating `SESSION_SECRET` ends them.
- **All services connect to PostgreSQL as the database owner;** separate least-privilege roles per component are still to do.
- **The per-IP login throttle** depends on the client address the ingress passes on, which changes between requests in the local k3d cluster; only the per-username limit is reliable there.

Also not built: Real order-creating requests to MyNature and Zentek Connect, and any deployment beyond the local k3d cluster.

## Language-model cost and the daily budget

- Every model call made in the cluster (classification, extraction, the resolution tie-break, reading the Sender's answer, embeddings, Benchmark replays, pseudonymisation) is recorded in `llm_usage` from the provider's token counts, with an estimated cost from `alc.llm_prices`. No prompt or response text is stored. A Benchmark run replayed on a developer machine (`python -m alc.benchmark run`) uses that developer's own key: it is neither checked against the daily budget nor recorded.
- Every chat call carries an output cap (`max_completion_tokens` per purpose, `LLM_MAX_COMPLETION_TOKENS_JSON` overrides it; a Benchmark replay is capped like the step it replays); embeddings have no output and a capped input.
- Before each call a guard compares today's spend (Europe/Berlin day) with the **daily budget** (default 5 USD) and the **daily token cap** (default 2 million tokens, which also bounds models without a price). Both are changed on the Agent page and audited. At or above either, the call is refused: a mail is left for later without counting an attempt (the sweep retries it after about 7 min), a Feedback Case waits pending without using an attempt, and a Benchmark run stops as "Stopped: daily budget" with the results so far. Work resumes by itself the next day or once the limit is raised. The guard is race-tolerant: at most one call per Worker in flight can overshoot.
- The Agent page shows today's spend against the budget, the last 14 days, cost by purpose (Benchmark runs and Feedback Case pseudonymisation under their own purposes) and the cost of each Conversation and step. The OpenAI tile on the Architecture page shows today's spend against the budget, warns from 80 % and turns degraded with "Daily budget reached".
- **Burst mail is excluded:** its stand-in makes no model call, records no usage, adds no cost, retrieves no knowledge and is never refused by the guard.

## Knowledge

- **Knowledge Entries** (`knowledge_entry`, every state in `knowledge_entry_version`) are definitions and rules the agent consults. A person creates, edits and archives them on the Knowledge page; a **Knowledge Proposal** (`knowledge_proposal`) is approved or rejected there, and approval writes the new entry version.
- **Retrieval:** the worker embeds each new entry version (`text-embedding-3-small`, stored with pgvector); before each model call that reads a mail (categorising, reading the mail, the Customer Resolution tie-break, reading the Sender's answer) it embeds the mail's subject and first 1500 characters and puts the up to four closest active entries for that step into the system prompt (reading the Sender's answer gets definitions only). Until an entry is embedded, when embedding fails or when the model is refused (a shared one-hour back-off), a trigram title match is used instead. Retrieval never blocks the agent. Which entry versions went into which call is recorded in `knowledge_use` and shown on the Inbound Mail page.
- **The skill API** (`/api/knowledge`, `/api/feedback`, `/api/benchmark`) is for the improvement skill on a developer machine: a bearer token (`SKILL_API_TOKEN`, compared in constant time, rate-limited) and switched off (404) while the token is empty. It can read entries, Feedback Cases and Benchmark runs, create Knowledge Proposals, queue a Benchmark run (one at a time, at most 20 a day through the API, recorded runs included), post Benchmark runs replayed outside the cluster and mark an open case addressed with the newest run of what is in effect in which it passed and no case that passed in an earlier such run fails; it cannot approve anything. Bodies over 512 KiB are refused (413) before they are read; malformed JSON is 422. `make skill-env` prints the URL and token as shell exports.

## Feedback Cases and the Benchmark

- **Marking:** "Mark as incorrect" on an Inbound Mail, a Conversation or the Agent page's run view opens a form: the stage that went wrong (Category, reading the mail, Customer Resolution, order details, reading the Sender's answer, other), the expected values and an optional note. The web stores that with references to the mail and Conversation and queues the case; it never calls the model.
- **Pseudonymisation** runs in a Worker (job `alc.job.feedback`): it builds the case's record (the relevant mail, what the agent did, the candidate directory entries it saw) and pseudonymises all of it in one pass: the structured knowns (Sender, Customer, Location), patterns (e-mail addresses, phone numbers, IBANs, order numbers, postcodes, streets, names after a greeting), a model pass that lists remaining personal spans (purpose `pseudonymisation`, budgeted), then a **fail-closed verifier**. Only a verified record is stored; otherwise the case is `blocked` and keeps no text. No raw mail text is written into a case or logged.
- **The Benchmark** is every open and addressed Feedback Case. "Run Benchmark" on the Feedback page queues a run (job `alc.job.benchmark`, one at a time); a Worker replays each case through the agent's current steps in a dry run (no mail sent, nothing recorded outside the run; the same strict resolution, confirmation backstop and date checks, with the mail's received time as today), at most two at once with a pause after each so mail handling continues, and scores each exactly against the expected values. A what-if run also treats open Knowledge Proposals as in effect. The run's cost is read back from `llm_usage`; it stops cleanly at the daily budget. A case that passed in the baseline and fails later is a Regression.
- The `improve-interpretation` skill reads cases through the skill API, proposes Knowledge Proposals for a person to approve, and puts only prompt and code changes into pull requests ([ADR-0002](adr/0002-public-repo-domain-data-in-database.md)).

## Timers, Stalled and the Salesforce Case

- The Scheduler's **timer pass** looks at every Order Draft waiting for its Sender. After 3 days (`REMINDER_AFTER_DAYS`) it sends one **Reminder** per waiting period (in Awaiting Confirmation the summary again if it is not known to have arrived). After 7 days (`STALL_AFTER_DAYS`) the draft becomes **Stalled**, a final Draft State, once (a conditional update) and never while an answer is waiting to be processed; nothing moves it out of Stalled afterwards. A later mail from the Sender is a new Inbound Mail that follows the Conversation.
- For each Stalled draft a **Salesforce Case** is created in the test org only while `SALESFORCE_CASE_ENABLED` is true (default false, sandbox hosts only); otherwise its payload is recorded as Stubbed. It is recorded before it is sent and never sent twice. The Salesforce tile on the Architecture page shows whether the switch is on and the Cases recorded as Stubbed or created.
- **"Skip time"** (developer tools, Conversation page) moves a Conversation's waiting period 1, 3 or 7 days into the past so the next timer pass acts on it.
