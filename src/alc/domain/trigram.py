"""pg_trgm's similarity measures in Python, for places without PostgreSQL.

The Benchmark replays Customer Resolution against a Feedback Case's candidate snapshot
and, from a developer machine, retrieves Knowledge Entries by title, both without the
database. These functions follow pg_trgm closely (words are runs of letters and digits,
lower-cased, padded with two spaces in front and one behind; trigrams are sets), but
`word_similarity` scores whole-word windows of the second string instead of arbitrary
trigram extents, so it can differ slightly from PostgreSQL's value. Pure: no I/O.
"""

from __future__ import annotations

import re

_WORD = re.compile(r"[^\W_]+")

# pg_trgm's default thresholds for the `%` and `<%` operators.
SIMILARITY_THRESHOLD = 0.3
WORD_SIMILARITY_THRESHOLD = 0.6


def _words(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


def _word_trigrams(word: str) -> set[str]:
    padded = f"  {word} "
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


def trigrams(text: str) -> set[str]:
    out: set[str] = set()
    for word in _words(text):
        out |= _word_trigrams(word)
    return out


def similarity(a: str, b: str) -> float:
    ta, tb = trigrams(a), trigrams(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def word_similarity(a: str, b: str) -> float:
    """How well `a` matches some run of whole words in `b` (shared / trigrams of a)."""
    ta = trigrams(a)
    if not ta:
        return 0.0
    words = [_word_trigrams(w) for w in _words(b)]
    if not words:
        return 0.0
    width = max(1, len(_words(a)) + 1)
    best = 0.0
    for start in range(len(words)):
        window: set[str] = set()
        for extent in words[start : start + width]:
            window |= extent
            best = max(best, len(ta & window) / len(ta))
            if best >= 1.0:
                return 1.0
    return best
