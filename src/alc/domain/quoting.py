"""Remove quoted text from a Sender's reply before the language model reads it.

A reply usually carries the agent's own mail below the Sender's new text: the summary
(with its fields) or the details request (with the known containers). Read back by the
model, that quoted text could look like a confirmation or like new details. This module
cuts it off deterministically. Pure: no I/O.

Removed: lines starting with ">", and everything from the first reply header on
(`Am … schrieb …:`, `On … wrote:`, an Outlook `Von:`/`From:` header block, the
`-----Ursprüngliche Nachricht-----` / `Original Message` separators) or from the first
line of one of ALC's own mails (the test-mode banner, the opening of each reply text).
"""

from __future__ import annotations

import re

from alc.domain.replies import BANNER_PREFIX, OWN_MARKERS

_SEPARATOR = re.compile(
    r"^\s*-{2,}\s*(ursprüngliche nachricht|original message|weitergeleitete nachricht|"
    r"forwarded message)\s*-{2,}",
    re.IGNORECASE,
)
_UNDERSCORES = re.compile(r"^\s*_{8,}\s*$")
_HEADER_START = re.compile(r"^\s*\*?(von|from)\s*:\*?\s", re.IGNORECASE)
_HEADER_FIELD = re.compile(
    r"^\s*\*?(gesendet|sent|datum|date|an|to|betreff|subject|cc)\s*:", re.IGNORECASE
)
_AM_SCHRIEB = re.compile(r"^\s*am\s.{3,160}\sschrieb\b", re.IGNORECASE)
_ON_WROTE = re.compile(r"^\s*on\s.{3,160}\swrote\b", re.IGNORECASE)
_WRAPPED_START = re.compile(r"^\s*(am|on)\s", re.IGNORECASE)
_WRAPPED_END = re.compile(r"\b(schrieb|wrote)\b.*:\s*$", re.IGNORECASE)


def _starts_quote(lines: list[str], i: int) -> bool:
    line = lines[i]
    if _SEPARATOR.match(line) or _UNDERSCORES.match(line):
        return True
    if _AM_SCHRIEB.match(line) or _ON_WROTE.match(line):
        return True
    # Gmail wraps a long "Am … schrieb … <\naddress>:" over two lines.
    if _WRAPPED_START.match(line) and i + 1 < len(lines) and _WRAPPED_END.search(lines[i + 1]):
        return True
    if _HEADER_START.match(line):
        following = lines[i + 1 : i + 5]
        return any(_HEADER_FIELD.match(f) for f in following)
    stripped = line.strip()
    if stripped.startswith(BANNER_PREFIX):
        return True
    return any(marker in stripped for marker in OWN_MARKERS)


def strip_quoted(body: str | None) -> str:
    """The Sender's own new text of a reply; "" when nothing but quoted text is left."""
    lines = (body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kept: list[str] = []
    for i, line in enumerate(lines):
        if _starts_quote(lines, i):
            break
        if line.lstrip().startswith(">"):
            continue
        kept.append(line.rstrip())
    return "\n".join(kept).strip()
