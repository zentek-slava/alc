# Remote systems are read-only, with two deliberate write exceptions

Every external system is read-only, and the mailbox is never modified (no moving, no marking as read). Order-creating Outbound Requests to MyNature and Zentek Connect are Stubbed: recorded and shown as "would have been sent". Exactly two Real writes exist:

1. **Agent Replies via SendGrid**, sent from one fixed, configured service address. The mail adapter enforces a recipient allowlist: every reply is redirected to an allowlisted address with a banner naming the intended recipient, and anything else is refused.
2. **A Salesforce Case in the test org** when an Order Draft becomes Stalled, behind a switch that is off by default.

Adding a third Real write, or loosening either guard, needs a new ADR. That includes configuration that loosens a guard: `SALESFORCE_ALLOW_NON_SANDBOX` lifts the sandbox-only host check for Cases and must stay false (its default) unless a new ADR allows otherwise.
