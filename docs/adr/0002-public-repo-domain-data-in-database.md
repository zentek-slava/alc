# The repository is public, so all domain content lives in the database

The repository stays public by decision. Knowledge Entries, Feedback Cases and the Benchmark therefore live only in the database and are never committed, even pseudonymised; the repository holds code, prompts, infrastructure and documentation that are safe for anyone to read.

## Consequences

- The improvement skill reads Feedback Cases through the local backend, submits knowledge changes as Knowledge Proposals approved in the UI, and puts only prompt and code changes into pull requests.
- Knowledge and Benchmark content is not versioned by git; the database is its only history.
- Any internal detail in a diff (customer data, credentials, process knowledge) is a compliance finding.
