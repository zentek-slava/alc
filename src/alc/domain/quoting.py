"""Remove quoted text from a Sender's reply before the language model reads it.

A reply usually carries the agent's own mail along with the Sender's new text: the
summary (with its fields) or the details request (with the known containers). Read back
by the model, that quoted text could look like a confirmation or like new details. This
module removes it deterministically and keeps everything the Sender wrote, wherever it
stands (above the quote, below it, or between quoted lines). Pure: no I/O.

The rule, line by line:

1. Lines starting with ">" (also after leading spaces or no-break spaces) are removed.
2. Reply headers are removed, and only the header lines themselves:
   - attribution lines with the header shape: they start like `Am …`, `On …`, `Le …`,
     `El …`, `Il …`, `Op …`, `W dniu …`, contain a digit (the date), end with a colon,
     and name the writer (`… schrieb …:`, `… hat … Folgendes geschrieben:`, `… wrote:`,
     …); also `<Name> schrieb am …:`, and Gmail's form wrapped over two lines. A
     sentence such as "Am Montag schrieb ich Ihnen bereits." is not a header;
   - Outlook-style header blocks: two or more consecutive `Field: value` lines in de,
     en, fr, es, it, nl or pl (Von/From/De/Da/Van/Od, Gesendet/Sent/Envoyé/…, An/To/…,
     Betreff/Subject/Objet/…), in any order (GMX and Web.de put `Gesendet:` first),
     with a sender field and a subject or sent field, an address ("@"), or three or
     more fields. "Von: Tor 3
     aus anfahren" followed by "Datum: Freitag passt" is the Sender's text;
   - separators (`-----Ursprüngliche Nachricht-----`, `Original Message`, forwarded
     message, their fr/es/it/nl/pl forms, a line of underscores) with the header fields
     that follow them.
3. Unquoted copies of ALC's own mails (Outlook copies the whole previous mail without
   ">", some clients re-wrap it) are removed by matching ALC's own template text, with
   whitespace normalised so a re-wrapped copy still matches:
   - a paragraph or line that is a long enough piece of one of the template texts (or
     the test-mode banner, or contains one of `OWN_MARKERS`) is ALC's own text anywhere;
     a "Guten Tag," directly above it goes with it;
   - after a reply header or such a piece, the "own context" is on: then also short
     template lines ("Guten Tag,", the closing), the summary field lines (`Standort:`,
     `Behälter:`, `Abfallart:`, `Leistung:`, `Menge:`, `Datum:`), list items ("- …") and
     a wrapped continuation of a field or list line (short, no sentence end) are ALC's.
     A ">" line ends the own context (the mail quotes with markers, so unquoted lines
     are the Sender's). Any other line is the Sender's and is kept, even inside a copy.
4. A reply header that follows an unquoted copy of ALC's own mail starts older history
   (the Sender's earlier mails); everything from there on is removed.

Known limit: a Sender line that happens to read like the summary (for example
"Datum: Montag") directly under a reply header without ">" markers is removed.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

from alc.domain.replies import (
    BANNER_PREFIX,
    GREETING,
    OWN_MARKERS,
    clarification_reply,
    confirmed_reply,
    declined_reply,
    details_reply,
    handed_over_reply,
    reminder_reply,
    summary_reply,
)


def _norm(text: str) -> str:
    return " ".join(text.replace("\u00a0", " ").replace("\u202f", " ").split()).casefold()


# --- ALC's own template text -------------------------------------------------------------

_SENTINEL = "\x00SUMMARY\x00"
_MISSING = ["service_point", "action", "requested_date"]


def _own_bodies() -> list[str]:
    unknown = [SimpleNamespace(container=None, waste_type=None)]
    drafts = [
        clarification_reply("T"),
        details_reply("T", _MISSING, unknown),
        summary_reply("T", _SENTINEL),
        confirmed_reply("T"),
        declined_reply("T"),
        handed_over_reply("T"),
        reminder_reply("T", "confirmation", summary=_SENTINEL),
        reminder_reply("T", "details", missing=_MISSING),
        reminder_reply("T", "clarification"),
    ]
    bodies = [d.body for d in drafts]
    bodies += [details_reply("T", [m], unknown).body for m in _MISSING]
    bodies.append(f"{BANNER_PREFIX} Intended recipient:")
    return bodies


_BODY_LINES = [
    [line for line in body.splitlines() if line.strip() and _SENTINEL not in line]
    for body in _own_bodies()
]
# One normalised string per template, its lines joined: a re-wrapped copy is a substring.
_CORPUS = "\n".join(_norm(" ".join(lines)) for lines in _BODY_LINES)
_EXACT_LINES = frozenset(_norm(line) for lines in _BODY_LINES for line in lines)
_BANNER = _norm(BANNER_PREFIX)
_MARKERS = tuple(_norm(m) for m in OWN_MARKERS)
_GREETING = _norm(GREETING)
_MIN_PIECE = 12  # a shorter piece only counts as a whole template line or a continuation
_STRONG_PIECE = 25  # long enough to be ALC's own text even without a header above it

_FIELD_LINE = re.compile(r"^(standort|behälter|abfallart|leistung|menge|datum)\s*:", re.I)
_LIST_LINE = re.compile(r"^[-•*]\s")
_SENTENCE_END = re.compile(r"[.!?]$")
_CONTINUATION_MAX = 40


def _strong_own(norm: str) -> bool:
    if norm.startswith(_BANNER) or any(m in norm for m in _MARKERS):
        return True
    return len(norm) >= _STRONG_PIECE and norm in _CORPUS


def _template_piece(norm: str) -> bool:
    return norm in _EXACT_LINES or (len(norm) >= _MIN_PIECE and norm in _CORPUS)


# --- reply headers -------------------------------------------------------------------------

_SEPARATOR = re.compile(
    r"^(-{2,}\s*(ursprüngliche nachricht|original-nachricht|original message|"
    r"weitergeleitete nachricht|forwarded message|message d'origine|message transféré|"
    r"mensaje original|mensaje reenviado|messaggio originale|messaggio inoltrato|"
    r"oorspronkelijk bericht|doorgestuurd bericht|wiadomość oryginalna|"
    r"oryginalna wiadomość|przekazana wiadomość)\s*-*|_{8,}|"
    r"begin forwarded message:|anfang der weitergeleiteten nachricht:)$",
    re.IGNORECASE,
)
_ATTRIBUTION = re.compile(
    r"^(am\s.*\d.*\sschrieb\s.*"
    r"|am\s.*\d.*\shat\s.*\sfolgendes geschrieben\s*"
    r"|.+\sschrieb am\s.*\d.*"
    r"|on\s.*\d.*\swrote\s*"
    r"|.+\swrote on\s.*\d.*"
    r"|le\s.*\d.*\sa écrit\s*"
    r"|el\s.*\d.*\sescribió\s*"
    r"|il\s.*\d.*\sha scritto\s*"
    r"|op\s.*\d.*\sschreef\s.*"
    r"|(w dniu|dnia)\s.*\d.*\s(pisze|napisał\(a\)|napisała|napisał)\s*):$",
    re.IGNORECASE,
)
_ATTRIBUTION_MAX = 300
_FIELD = re.compile(r"^\*?(?P<name>[^\W\d_][\w ]{0,15}?)\s*\*?\s*:\*?(?P<value>.*)$")
_FROM_FIELDS = frozenset({"von", "from", "de", "da", "van", "od"})
_SUBJECT_FIELDS = frozenset(
    {"betreff", "subject", "objet", "asunto", "oggetto", "onderwerp", "temat"}
)
_OTHER_FIELDS = frozenset(
    {
        *("gesendet", "datum", "an", "cc", "bcc", "kopie"),
        *("sent", "date", "to"),
        *("envoyé", "à", "cci"),
        *("enviado", "para", "fecha", "cco"),
        *("inviato", "a", "data", "ccn"),
        *("verzonden", "aan"),
        *("wysłano", "do", "dw", "udw"),
    }
)
_SENT_FIELDS = frozenset(
    {"gesendet", "sent", "envoyé", "enviado", "inviato", "verzonden", "wysłano"}
)
_ALL_FIELDS = _FROM_FIELDS | _SUBJECT_FIELDS | _OTHER_FIELDS


def _field(line: str) -> tuple[str, str] | None:
    match = _FIELD.match(line.strip())
    if not match:
        return None
    name = match["name"].strip().casefold()
    return (name, match["value"]) if name in _ALL_FIELDS else None


def _field_run(lines: list[str], i: int) -> list[tuple[str, str]]:
    run = []
    while i + len(run) < len(lines):
        field = _field(lines[i + len(run)])
        if field is None:
            break
        run.append(field)
    return run


def _is_attribution(text: str) -> bool:
    text = text.strip()
    return len(text) <= _ATTRIBUTION_MAX and bool(_ATTRIBUTION.match(text))


def _header_length(lines: list[str], i: int) -> int:
    """How many lines from `i` form a reply header (0: none starts there)."""
    line = lines[i].strip()
    if _SEPARATOR.match(line):
        return 1 + len(_field_run(lines, i + 1))
    if _is_attribution(line):
        return 1
    # Gmail wraps a long "Am … schrieb … <\naddress>:" over two lines.
    if i + 1 < len(lines) and not line.endswith(":"):
        following = lines[i + 1].strip()
        if following.endswith(":") and _is_attribution(f"{line} {following}"):
            return 2
    run = _field_run(lines, i)
    names = {name for name, _ in run}
    if (
        len(run) >= 2
        and names & _FROM_FIELDS
        and (
            names & (_SUBJECT_FIELDS | _SENT_FIELDS)
            or len(run) >= 3
            or any("@" in value for _, value in run)
        )
    ):
        return len(run)
    return 0


# --- the pass ------------------------------------------------------------------------------


def _quoted(line: str) -> bool:
    return line.lstrip().startswith(">")


class _Reader:
    def __init__(self) -> None:
        self.kept: list[str] = []
        self.own_context = False
        self.copy_seen = False  # an unquoted copy of ALC's own mail was removed

    def enter_own(self) -> None:
        if not self.own_context:
            # A "Guten Tag," directly above ALC's own text belongs to it.
            while self.kept and not self.kept[-1].strip():
                self.kept.pop()
            if self.kept and _norm(self.kept[-1]) == _GREETING:
                self.kept.pop()
        self.own_context = True
        self.copy_seen = True

    def paragraph(self, lines: list[str]) -> None:
        whole = _norm(" ".join(lines))
        if _strong_own(whole) or (self.own_context and _template_piece(whole)):
            self.enter_own()
            return
        run = ""  # the template text of the own lines just before, for wrapped sentences
        structured = False  # the line before was a removed field or list line
        for line in lines:
            norm = _norm(line)
            joined = f"{run} {norm}".strip()
            if _strong_own(norm):
                self.enter_own()
                run, structured = norm, False
            elif self.own_context and run and joined in _CORPUS:
                run, structured = joined, False
            elif self.own_context and _template_piece(norm):
                self.copy_seen = True
                run, structured = norm, False
            elif self.own_context and (_FIELD_LINE.match(norm) or _LIST_LINE.match(norm)):
                self.copy_seen = True
                run, structured = "", True
            elif (
                self.own_context
                and structured
                and len(norm) <= _CONTINUATION_MAX
                and not _SENTENCE_END.search(norm)
            ):
                run = ""
            else:
                self.kept.append(line)
                run, structured = "", False


def strip_quoted(body: str | None) -> str:
    """The Sender's own text of a reply; "" when nothing but quoted text is left."""
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.replace("\u00a0", " ").rstrip() for line in text.split("\n")]
    reader = _Reader()
    i = 0
    while i < len(lines):
        line = lines[i]
        if _quoted(line):
            reader.own_context = False
            i += 1
            continue
        if not line.strip():
            if not reader.own_context:
                reader.kept.append("")
            i += 1
            continue
        header = _header_length(lines, i)
        if header:
            if reader.copy_seen:
                break  # older history below ALC's own mail
            reader.own_context = True
            i += header
            continue
        end = i
        while (
            end < len(lines)
            and lines[end].strip()
            and not _quoted(lines[end])
            and (end == i or not _header_length(lines, end))
        ):
            end += 1
        reader.paragraph(lines[i:end])
        i = end
    return re.sub(r"\n{3,}", "\n\n", "\n".join(reader.kept)).strip()
