"""The Benchmark: every open and addressed Feedback Case replayed through the agent's
real interpretation code (same prompts, adapters and knowledge retrieval) in a dry-run
harness, and scored.

- `harness`: the dry run (no Agent Reply sent, no Outbound Request, no write to the
  Conversation tables; directory lookups served from the case's candidate snapshot).
- `knowledge`: what-if retrieval (open Knowledge Proposals treated as active) and the
  in-memory store used outside the cluster.
- `runner`: replays and scores cases and records a run.
- `__main__`: `python -m alc.benchmark run [--with-proposals id,id] [--api URL]`.
"""

from __future__ import annotations

import hashlib
from importlib import resources

# The prompts that interpret mail; their hash is the prompt version of a case or run.
INTERPRETATION_PROMPTS = ("classify", "extract", "resolve", "reply", "knowledge")


def prompt_version() -> str:
    """A short hash of the interpretation prompts as installed (or in the working copy)."""
    digest = hashlib.sha256()
    for name in INTERPRETATION_PROMPTS:
        text = resources.files("alc.prompts").joinpath(f"{name}.md").read_bytes()
        digest.update(name.encode() + b"\0" + text + b"\0")
    return "prompts-" + digest.hexdigest()[:12]
