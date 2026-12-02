## Project

ALC turns Customer emails into Order Drafts. Vocabulary is in `GLOSSARY.md`; decisions are in `docs/adr/`. Use glossary terms exactly, in code, UI and docs.

## Hard rules

- **The repository is public** (ADR-0002). Never commit credentials, customer data, real mail text, Knowledge Entry content or Benchmark data. Test fixtures are synthetic.
- **Remote systems are read-only** (ADR-0004). The only Real writes are allowlisted SendGrid mail and the switched Salesforce test-org Case. Never modify the mailbox. Do not add a Real write or loosen a guard without a new ADR.
- **Every UI change follows `docs/ui-guidelines.md`**: existing component macros, tokens only, and its checklist. Extend the guidelines in the same change when something new is needed.
- **Merging into `main` requires a passing compliance review** of that exact commit. Run the `compliance-review` skill; a hook blocks the merge otherwise. Do not bypass or edit the hook to get a merge through.

## Agent skills

### Issue tracker

Issues are tracked in this repo's GitHub Issues via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one root `GLOSSARY.md` + `docs/adr/`. See `docs/agents/domain.md`.
