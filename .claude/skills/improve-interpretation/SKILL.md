---
name: improve-interpretation
description: Work through open Feedback Cases (mails the agent handled wrongly) and fix them with Knowledge Proposals, prompt changes or code changes, proven by the Benchmark with no regression. Use when asked to improve the agent, work on Feedback Cases, or make the Benchmark pass.
---

# Improve interpretation

Feedback Cases are mails a person marked as handled wrongly, pseudonymised, with what the agent did and what would have been right. The Benchmark replays every open and addressed case through the agent's real interpretation code and scores it exactly. This skill fixes open cases and proves the fix: the targeted cases pass and nothing that passed before fails.

## Steps

1. **Reach the backend.** Run `eval "$(make skill-env)"` (sets `ALC_URL` and `SKILL_API_TOKEN` in this shell; both already in the environment also work; the helper refuses to guess a URL). Never write the token to a file, a command line you paste into a report, or a commit. Check with `uv run python -m alc.benchmark cases --api "$ALC_URL"`. Stop and report if the API answers 401 or 404 (token missing or wrong).
2. **Read the cases.** `python3 .claude/skills/improve-interpretation/api.py get "/api/feedback/cases?status=open"`. For each case note its id, `stage`, `what_wrong`, `expected` against `actual`, `knowledge_used`, `prompt_version` and `latest_result`. Cases still being pseudonymised or blocked by the verifier are not served; that is expected. Read `GLOSSARY.md`, the prompts in `src/alc/prompts/` and `docs/adr/` before deciding anything.
3. **Group by root cause**, not by case: e.g. an unknown internal term (several stages), a Category rule, a resolution tie-break, a date or quantity rule, a reply phrasing. For each group choose the smallest fix of one kind:
   - **Type knowledge** (a term, a customer's habit, a business rule only Zentek knows): a Knowledge Proposal. Write the JSON to a temporary file outside the repository and send it with `python3 .claude/skills/improve-interpretation/api.py post /api/knowledge/proposals <file>`: `title`, `body` (short, general, no names or numbers from the case), `kind` (`definition` | `rule` | `example`), `applies_to` (`classification` | `extraction` | `resolution` | `reply_interpretation` | `all`), `rationale` (what goes wrong without it, with the full case ids), `source_ref` (`feedback:` plus the 8-character short ids, comma separated, at most 64 characters), and `entry_id` to change an existing entry. Use the exact term as it appears in the mails as the `title`: a new entry has no embedding until the worker makes one, and without embeddings it is found only by its title. Never edit or approve entries yourself; a person approves proposals on the Knowledge page.
   - **Prompt** (the instruction is wrong or missing for every mail): edit `src/alc/prompts/*.md` on a branch.
   - **Code** (parsing, normalising, a rule the code applies): change `src/alc/` on a branch, with a unit test built from an **invented** example.
   Never paste Feedback Case text (subjects, bodies, notes, names, numbers, even pseudonymised) into the repository, a test, a commit message or a pull request (ADR-0002). Only case ids, stages and counts leave the API.
4. **Baseline.** `uv run python -m alc.benchmark queue --api "$ALC_URL"`: an in-cluster run of what is in effect now. Note its id, score and the failing case ids.
5. **What-if.** For proposals: `uv run python -m alc.benchmark queue --api "$ALC_URL" --with-proposals <id>,<id>` (open proposals treated as active, nothing approved). For prompt or code changes in the working copy: `uv run python -m alc.benchmark run --api "$ALC_URL" [--with-proposals ...]` (replays locally with this machine's `OPENAI_*` key and records a run with trigger `skill`). Both print passing, failing and regressed case ids against the baseline.
6. **Iterate** until every targeted case passes and the regression list is empty. The model is not deterministic: a case that flips between two runs with nothing changed (it shows up as a "regression" or passes in the baseline) is unstable, not fixed; give it the same treatment as a failing case and confirm with a second run. Change the fix, never the test or the case: do not weaken an assertion, delete or dismiss a case, or narrow what is scored. If a fix that makes the cases pass would break a hard rule (ADR-0001 autonomy limits, ADR-0004 read-only remotes, the confirmation step, who receives replies), or two cases contradict each other, stop and report instead.
7. **Hand over.**
   - Prompt or code changes: commit on a branch and open a pull request whose description has the baseline and what-if scores (passed of scored, percentages, per stage), the case ids fixed and "regressions: none". Run the `compliance-review` skill before it is merged.
   - Knowledge Proposals: list their ids and titles; a person approves them on the Knowledge page.
8. **Mark addressed** only once the change is in effect (proposals approved, pull request merged and deployed): run `uv run python -m alc.benchmark queue --api "$ALC_URL"` again, then write `{"run_id": "<that run>"}` to a temporary file and for each fixed case run `python3 .claude/skills/improve-interpretation/api.py post /api/feedback/cases/<id>/addressed <file>`. The API refuses a what-if run, a run in which the case failed, and a run with any regression.
9. **Report**: cases worked on (ids, stage, root cause group), the fix for each group and its kind, baseline and final scores, proposals awaiting approval, pull requests, cases marked addressed, and anything left open with the reason.

## Rules

- The skill API cannot approve proposals, edit entries, read raw mail, or dismiss cases, by design. Do not look for another way (database access, the UI session, logs).
- Pseudonymised cases are still case data: keep them in API responses and temporary files outside the repository, and delete those files when done.
- Prefer knowledge for anything specific to Zentek or its customers, a prompt change for anything every mail needs, and code only for deterministic handling.
