---
name: compliance-review
description: Review a change against the DSGVO/NIS2 checklist and write the report the merge gate requires. Use before merging any pull request or branch into main, or when asked for a compliance, DSGVO, GDPR or NIS2 check.
---

# Compliance review

Merging into `main` is blocked by `.claude/hooks/compliance-gate.sh` until a passing report exists for the exact commit being merged. This skill produces that report.

## Steps

1. **Fix the target commit.** For a pull request: `gh pr view <n> --json headRefOid -q .headRefOid`. For a local branch: `git rev-parse <branch>`. Everything must be committed; a dirty tree is not reviewable.
2. **Get the diff** against the merge base: `git diff $(git merge-base main <sha>)..<sha>`, plus the list of changed files.
3. **Read** `docs/compliance/checklist.md`, `docs/compliance/processors.md`, and the ADRs in `docs/adr/`.
4. **Evaluate every checklist item** (A1–A8, B1–B10) against the diff: `pass`, `fail`, or `n/a`, with a one-line reason citing `file:line` for anything that is not `n/a`. Read the surrounding code where the diff alone does not show whether a guard holds. Judge the change, not the whole repository; a known open item fails only if the diff makes it worse.
5. **Run the mechanical checks** and include their results:
   - `gitleaks detect --no-banner --redact --log-opts="$(git merge-base main <sha>)..<sha>"` (B1, A8)
   - `grep -rnE "verify\s*=\s*False" services/ packages/` (B6)
   - any new entry in a dependency manifest or image reference is pinned (B7)
6. **Write the report** to `.compliance/<full-sha>.md`. The first line is exactly `RESULT: PASS` or `RESULT: FAIL`; then the commit, date, the item table, and for a fail the findings with the fix needed. One `fail` item means `RESULT: FAIL`.
7. **On fail:** report the findings and stop. Fixes create a new commit, which needs a new review; never edit a report to turn a fail into a pass.

## Rules

- The review is independent of the author: when the change was written in this session, run the evaluation in a fresh subagent that receives the diff and the checklist, not the reasoning behind the change.
- `.compliance/` is git-ignored; reports are local evidence for the gate, and the item table is also pasted into the pull request description.
- Never write a report for a commit you did not diff.
