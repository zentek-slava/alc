# ALC (AL-Customer)

ALC reads a shared mailbox, recognises when a Customer is asking for a waste-disposal order, and converses with the Sender until an Order Draft is confirmed.

## Language

### Parties

**Customer**:
A company known to Zentek that has Locations and an order history.
_Avoid_: Client, Kunde, account

**Sender**:
The person who wrote an Inbound Mail. One Customer has many Senders.
_Avoid_: Client, user, contact

**Disposer**:
The waste-disposal partner that performs the service at a Location.
_Avoid_: Entsorger, supplier, provider

**Location**:
A Customer's place of service where containers stand and are collected.
_Avoid_: Site, Standort, Leistungsort, address

**Service point**:
One container position at a Location, with its container and waste type; an order is placed for a service point.
_Avoid_: Container, position, slot

### Mail

**Inbound Mail**:
A message read from the mailbox. It has exactly one Category.
_Avoid_: Email, message, record

**Category**:
The kind of request an Inbound Mail carries: New Order Request, Order Change/Cancellation, Reklamation, General Inquiry, or Not Relevant.
_Avoid_: Intent, scenario, label, type

**Reklamation**:
A complaint about a service that was performed wrongly or not at all.
_Avoid_: Complaint, claim

**Agent Reply**:
A mail the agent writes to a Sender.
_Avoid_: Response, answer, notification

**Conversation**:
The thread of Inbound Mails and Agent Replies around one Order Draft.
_Avoid_: Thread, case, ticket

**Thread token**:
The reference in every Agent Reply's subject (for example `[ALC-7F3K9Q2M8XWD]`) that attaches the Sender's reply to its Conversation. A reference, not a secret, and only half of the check: the reply must also come from the Sender (or the address the replies were redirected to). An unknown token, a token from another address, or the token of a finished Conversation makes a mail an ordinary new Inbound Mail (one that follows a finished Conversation is linked to it).
_Avoid_: Ticket number, case id

### Orders

**Order Draft**:
The agent's evolving proposal for one order, built from an Inbound Mail and the Customer's order history.
_Avoid_: Order, request, proposal

**Draft State**:
Where an Order Draft stands: Resolving Customer, Collecting Details, Awaiting Confirmation, then one of Confirmed, Declined, Stalled, or Handed to Human. These four are final: an Order Draft never leaves them.
_Avoid_: Status, phase, step

**Hand-over reason**:
Why an Order Draft was Handed to Human, in plain words: the Customer stayed unclear after one clarification, details were still missing after the last request, no answer to the summary was understood, the service point left the Location directory, the language model was unavailable, a reply could not be sent, the requested date passed before the order was recorded, processing failed repeatedly, or the Conversation reached its mail limit without a confirmed order.
_Avoid_: Error, failure reason

**Reminder**:
The one Agent Reply per waiting period that the scheduler's timer pass sends when the Sender has not answered for 3 days. In Awaiting Confirmation, when the last summary is not known to have reached the Sender as the draft is now, the summary is sent again instead.
_Avoid_: Follow-up, nudge

**Stalled**:
The final Draft State of an Order Draft whose Sender did not answer for 7 days; set by the timer pass, never while an answer is waiting to be processed or the agent is paused. A Salesforce Case asks a person to follow up (Stubbed while its switch is off). A later mail from the Sender is a new Inbound Mail that follows the Conversation.
_Avoid_: Expired, timed out, abandoned

**Step log**:
The record of each step the agent took in a Conversation (which step, when, what started it, and the Order Draft's structured fields afterwards), shown on the Agent page. Never holds mail text.
_Avoid_: Trace, audit trail (the audit log is separate)

**Customer Resolution**:
Determining which Customer and Location an Inbound Mail refers to. Strict: a match decides alone only with an exactly matching company plus an agreeing postcode or street, or a cited order the mail does not contradict; otherwise the tie-break or the Sender decides.
_Avoid_: Matching, identification, lookup

**Location directory**:
ALC's minimised, searchable copy of recent order history, used for Customer Resolution.
_Avoid_: Cache, customer database, index

**Outbound Request**:
A request to an external system that results from an Order Draft. It is either Stubbed (recorded only) or Real (actually sent).
_Avoid_: Call, write, notification

### Learning

**Knowledge Entry**:
A definition or rule the agent consults when interpreting an Inbound Mail.
_Avoid_: Document, article, RAG chunk

**Knowledge Proposal**:
A suggested new or changed Knowledge Entry awaiting a person's approval.
_Avoid_: Suggestion, draft entry

**Daily budget**:
The most the language model may cost per day (Europe/Berlin), in estimated US dollars, plus a daily token cap; set on the Agent page. When reached, the agent pauses: mail waits and continues the next day or once the limit is raised.
_Avoid_: Quota, spending cap, rate limit

**Feedback Case**:
An Inbound Mail that a person marked as wrongly handled, with what the agent did and the correction, stored pseudonymised.
_Avoid_: Bug, flag, incorrect email

**Benchmark**:
The full set of Feedback Cases, re-run to score the agent.
_Avoid_: Eval set, test set

**Benchmark run**:
One replay of every open and addressed Feedback Case through the agent's interpretation in a dry run, scored exactly; a what-if run also treats open Knowledge Proposals (or working-copy prompts) as in effect.
_Avoid_: Eval, test run

**Regression**:
A Feedback Case that passed in the baseline Benchmark run and fails in a later one.
_Avoid_: Breakage
