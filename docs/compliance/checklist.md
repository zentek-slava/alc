# DSGVO / NIS2 compliance checklist

Every change is reviewed against this list before it is merged. The `compliance-review` skill evaluates the diff item by item; a merge is blocked until a passing report exists for the commit being merged (see `.claude/hooks/compliance-gate.sh`).

Each item is answered **pass**, **fail**, or **n/a** with a one-line reason. Any **fail** fails the review.

## A. Personal data (DSGVO)

- **A1 Data minimisation (Art. 5(1)(c))** — The change stores or forwards no personal data beyond what the feature needs. New fields holding names, addresses, phone numbers or mail content are justified.
- **A2 Purpose limitation (Art. 5(1)(b))** — Personal data is used only for handling the Conversation it arrived in, or pseudonymised for Feedback Cases.
- **A3 Storage limitation (Art. 5(1)(e))** — Every new store of mail content or Sender data is covered by the retention purge (default: 90 days after the Conversation's last activity, at most 180 days after it started; mail outside a Conversation 90 days after receipt). Nothing bypasses it. Rows kept beyond it hold no personal data: language-model usage rows (`llm_usage`: purpose, model, token counts, estimated cost) survive the purge with their Conversation and Inbound Mail links set to null and are deleted after 400 days.
- **A4 Pseudonymisation (Art. 25, 32)** — Feedback Cases and the Benchmark contain only pseudonymised text. No raw mail content is copied into them.
- **A5 Processors and transfers (Art. 28, 44 ff.)** — No new external recipient of personal data is introduced without being added to `docs/compliance/processors.md`. Data sent to the LLM provider is limited to what the step needs.
- **A6 Data subject rights (Art. 15–17)** — Personal data of one Sender remains findable and deletable: new tables holding it reference the Inbound Mail or Conversation they came from.
- **A7 Logs** — Application logs, traces and error reports contain no mail bodies, addresses or other personal data; identifiers only.
- **A8 Public repository** — The diff contains no customer data, Knowledge Entry content, Benchmark data, real mail text, internal hostnames or credentials (ADR-0002). Test fixtures are synthetic.

## B. Security of processing (DSGVO Art. 32, NIS2 Art. 21)

- **B1 Secrets** — No credential, key or token is committed or logged. Secrets reach services only through Kubernetes Secrets fed from git-ignored files.
- **B2 Access control** — Every new UI route or API endpoint requires an authenticated session unless it is a health probe. No personal data is exposed unauthenticated.
- **B3 Audit trail** — Actions that change state on behalf of a person or the agent (Draft State changes, Outbound Requests, approvals, Feedback Cases) are written to the audit log with actor and time.
- **B4 Write guards (ADR-0004)** — No new Real write to a remote system. The SendGrid recipient allowlist and the Salesforce Case switch are not weakened or bypassed. The mailbox is not modified.
- **B5 Input handling** — Mail content is treated as untrusted: it is escaped when rendered, never executed, never interpolated into SQL, and cannot instruct the agent to change recipients, skip confirmation, or call tools outside its step. A confirmation counts only when the Sender's own text is a plain agreement (deterministic backstop), and no mail can move an Order Draft out of a final Draft State.
- **B6 Transport and storage encryption** — New remote calls use TLS with certificate verification enabled. No `verify=False`.
- **B7 Supply chain (NIS2 Art. 21(2)(d))** — New dependencies, including build-time ones and what they pull in, are pinned to exact versions, come from the official registry, are actively maintained, and are necessary. Container images are pinned by tag or digest.
- **B8 Availability and recovery (NIS2 Art. 21(2)(c))** — Workers remain stateless; work is not lost when a pod is killed (queue redelivery, checkpointed agent state). Infrastructure changes are expressed in `infra/` only.
- **B9 Incident detection (NIS2 Art. 21(2)(b), Art. 23)** — Failures of external systems and guard refusals are logged as events and visible on the Architecture page; they are not swallowed silently.
- **B10 Least privilege** — New credentials, Kubernetes service accounts and database roles have only the permissions the component needs.

## Known open items

Tracked as issues; they do not fail a review unless the diff makes them worse.

- Sender identity is not verified (ADR-0001). Must be resolved before any order-creating Outbound Request becomes Real.
- The LLM provider receives mail content. A data processing agreement and region decision are required before real Customer mail is processed.
- UI login uses local accounts; single sign-on is required before any non-local deployment.
- Sessions are signed cookies with an absolute 8-hour lifetime but no server-side store, so a session cannot be revoked before it expires (only by rotating `SESSION_SECRET`).
- All services connect to PostgreSQL as the database owner (a superuser in the local cluster). Separate non-superuser roles per component (migrate owns the schema, the others get only the table rights they need) are still to do (B10).
- The per-IP part of the login throttle depends on the client address the ingress passes on. In the local k3d cluster that address changes between requests, so only the per-username limit works reliably there.
- Feedback Cases are exempt from the mail retention purge: they hold only pseudonymised text (A4) and are kept as the Benchmark. The purge deletes the Inbound Mail and Conversation they came from; the case's references to them become empty (foreign keys `ON DELETE SET NULL`). Pseudonymisation is automated and fail-closed: every free-text part of a case (subject, body, the reviewer's note, free-text fields of the draft, the candidates and the expected values) goes through the known values, the patterns and the model pass (in overlapping chunks, so no part is unseen), and a verifier independent of the replacer checks every registered value again. A case is `blocked` and keeps no text when the verifier objects or when any part cannot be shown to the model. A two-letter name, or a name equal to a word the agent reads, is replaced only in context unless the model flags it; a known two-letter name left standing alone blocks the case. Recall is still not perfect: a name the patterns, the known directory values and the model all miss stays in the case. A case keeps the mail's received day only, and the staff usernames who created and changed it. A retention period or review for Feedback Cases themselves is still to be decided.
- Retention of mail and Sender data is 90 days after the Conversation's last activity, capped at 180 days from the Conversation's start (`RETENTION_DAYS`, `CONVERSATION_MAX_AGE_DAYS`); an Inbound Mail outside a Conversation goes 90 days after receipt. A Conversation that keeps receiving mail therefore keeps its data up to 180 days.
- A Salesforce Case, once created in the test org, is never deleted by ALC: it holds the Sender's address, the Customer's name and number and the Location's name and address beyond the retention purge, and its only local pointer (the Outbound Request) goes with the Conversation. Deleting it is a manual step in Salesforce.
- The Location directory keeps Customer and Location names and Location addresses for 13 months after an entry was last seen in order history (ADR-0005), outside the mail retention.
- The skill API uses one shared static bearer token (`SKILL_API_TOKEN`) without rotation or expiry, and its rate limit is counted per web process, so it scales with the number of web pods.
- The improvement skill passes pseudonymised Feedback Case text into the context of the coding agent that runs it, and so to that agent's model provider (`docs/compliance/processors.md`). A data processing agreement and region decision for that provider are required before cases from real Customer mail are worked on that way.
- `SALESFORCE_ALLOW_NON_SANDBOX` (default false) lifts the sandbox-only guard for Salesforce Cases by configuration; it must stay false unless a new ADR allows otherwise (ADR-0004).
- There are no roles: every local account can approve Knowledge Proposals, change the daily budget and, where the dev tools are on, simulate a Sender reply (which can confirm an Order Draft).
- The session cookie has no `Secure` flag (`SESSION_COOKIE_SECURE` defaults to false) and no HSTS header is sent, because the local cluster serves plain http. Both are required before any non-local deployment.
- The daily budget guard fails open: if the database cannot be read when a call is checked, the call is made (and logged as `llm_budget_check_failed`).
- No request body size limit is enforced outside `/api/*`; a large form post is read in full by the web.
- The web runs uvicorn with `--forwarded-allow-ips "*"`: safe only while the network policy admits traffic to the web from the ingress alone, which then is the only source of `X-Forwarded-For`.
- The internal order-history column names appear in the public repository (the field allowlist in `src/alc/domain/directory.py`). Accepted by the owner's decision to keep the repository public (ADR-0002); not to be moved.
