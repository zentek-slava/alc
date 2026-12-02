# The agent finalises Order Drafts without internal approval

An Order Draft becomes Confirmed as soon as the Sender confirms the agent's summary; no Zentek employee approves it first. We chose this over a human-approval step because the goal is to remove manual order entry entirely, and the Sender's explicit confirmation plus after-the-fact Feedback Cases are the quality controls.

## Consequences

- People see only flagged drafts (Handed to Human, Stalled) and review the rest afterwards.
- Sender identity is not verified, so anyone who can describe a Customer convincingly can obtain a Confirmed draft. This is acceptable only while order-creating Outbound Requests are Stubbed (ADR-0004) and must be revisited before they become Real.
