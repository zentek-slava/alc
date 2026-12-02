# External systems and data flows

Every external system ALC talks to, what it receives, and whether ALC writes to it. Adding a row is a compliance-relevant change (checklist A5, B4).

| System | Direction | Personal data sent | Personal data received | Write? |
|---|---|---|---|---|
| Microsoft Graph (mailbox) | read | none | mail content, Sender address | no — mailbox is never modified |
| Snowflake | read | search terms from mail (company, address) | Customer, Location, Disposer contact data | no |
| OpenAI API | request/response | mail content needed for the step | none | no persistent write by ALC |
| SendGrid | send | Agent Reply text, allowlisted recipient | none | **yes** — allowlisted recipients only (ADR-0004) |
| Salesforce (test org) | write | Stalled draft summary | none | **yes** — switched, off by default (ADR-0004) |
| MyNature | none | — | — | Stubbed only |
| Zentek Connect | none | — | — | Stubbed only |
