# External systems and data flows

Every external system ALC talks to, what it receives, and whether ALC writes to it. Adding a row is a compliance-relevant change (checklist A5, B4).

| System | Direction | Personal data sent | Personal data received | Write? |
|---|---|---|---|---|
| Microsoft Graph (mailbox) | read | none | mail content, Sender address | no — mailbox is never modified |
| Snowflake (order history, HTTP endpoint) | read | an order-number pattern only (`EN26…%`, or a number the Sender cited); no mail text, no search terms | order positions: Customer, Location, service point, container, waste type, Disposer. Contact fields (contact person, Disposer e-mail, phone, street, postcode, town) are dropped on receipt and never stored (ADR-0005) | no — POST used as a read query, nothing else is called |
| OpenAI API | request/response | mail content needed for the step (classification, extraction, reading the Sender's answer); for the Customer Resolution tie-break the extracted search terms and up to eight candidate Customers/Locations (names and addresses, no customer numbers); up to four Knowledge Entries (title and text) in the system prompt of each of these calls. **Embeddings** (`text-embedding-3-small`, called by the worker only): the title and text of each Knowledge Entry version, and as a retrieval query per LLM call the mail's subject and the first 1500 characters of its body | none | no persistent write by ALC |
| SendGrid | send | Agent Reply text (with the intended Sender address in the test-mode banner), sent to the first `MAIL_ALLOWLIST` address only; Reply-To is the shared mailbox; click and open tracking off | none | **yes** — every reply redirected to the allowlist; refused when the allowlist or `MAIL_FROM` is missing (ADR-0004) |
| Salesforce (test org) | write | Stalled draft summary | none | **yes** — switched, off by default (ADR-0004) |
| MyNature | none | — | — | Stubbed only: the create-order request is recorded in `outbound_request`, never sent |
| Zentek Connect | read | a MyNature order number (`GET /public-api/order-by-mynature-number/{n}`, Basic auth) | whether that order exists (the response is not stored) | no — GET only; the order-creating request is Stubbed (recorded, never sent) |
