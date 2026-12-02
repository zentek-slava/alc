#!/usr/bin/env bash
# PreToolUse hook (Bash): blocks merging into main until a passing DSGVO/NIS2
# compliance report exists for the exact commit being merged.
# Reports are written by the `compliance-review` skill to .compliance/<sha>.md
# with "RESULT: PASS" or "RESULT: FAIL" as the first line.
set -euo pipefail

input="$(cat)"
cmd="$(printf '%s' "$input" | jq -r '.tool_input.command // ""')"
root="${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"

block() {
  echo "Compliance gate: $1" >&2
  echo "Run the compliance-review skill for this change, fix any findings, then retry." >&2
  exit 2
}

sha=""
if printf '%s' "$cmd" | grep -Eq '(^|[;&|[:space:]])gh[[:space:]]+pr[[:space:]]+merge([[:space:]]|$)'; then
  # PR number/branch/url is the first non-flag argument after "merge", if any.
  target="$(printf '%s' "$cmd" | sed -E 's/.*gh[[:space:]]+pr[[:space:]]+merge//' | tr ' ' '\n' | grep -Ev '^(-|$)' | head -1 || true)"
  sha="$(cd "$root" && gh pr view ${target:+"$target"} --json headRefOid -q .headRefOid 2>/dev/null || true)"
  [ -n "$sha" ] || block "could not determine the pull request's head commit."
elif printf '%s' "$cmd" | grep -Eq '(^|[;&|[:space:]])git[[:space:]]+merge([[:space:]]|$)'; then
  branch="$(cd "$root" && git rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
  [ "$branch" = "main" ] || exit 0
  ref="$(printf '%s' "$cmd" | sed -E 's/.*git[[:space:]]+merge//' | tr ' ' '\n' | grep -Ev '^(-|$)' | head -1 || true)"
  case "$ref" in ""|--abort|--continue|--quit) exit 0 ;; esac
  sha="$(cd "$root" && git rev-parse --verify "$ref^{commit}" 2>/dev/null || true)"
  [ -n "$sha" ] || block "could not resolve the commit being merged ($ref)."
elif printf '%s' "$cmd" | grep -Eq '(^|[;&|[:space:]])git[[:space:]]+push[[:space:]]'; then
  # Pushing main itself is fine once its commits were merged through the gate;
  # a refspec that puts another ref onto main (src:main) bypasses it.
  src="$(printf '%s' "$cmd" | grep -oE '[^[:space:]:]+:(refs/heads/)?main([[:space:]]|$)' | head -1 | cut -d: -f1 || true)"
  case "$src" in ""|main|refs/heads/main) exit 0 ;; esac
  block "pushing '$src' directly onto main bypasses the review."
else
  exit 0
fi

report="$root/.compliance/$sha.md"
[ -f "$report" ] || block "no compliance report for commit ${sha:0:12}."
head -1 "$report" | grep -q '^RESULT: PASS$' || block "the compliance report for commit ${sha:0:12} is not a pass."
exit 0
