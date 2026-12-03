"""A deterministic backstop for the Sender's answer to a summary. Pure: no I/O.

The language model classifies the answer (confirm, decline, change, unclear). A
confirmation finalises an order, so the model's `confirm` is accepted only when the
Sender's own text (quoted text already removed) is also a plain agreement here. The
check is structural: what is left after taking away the greeting, the closing formula
and the signature block below it must consist only of agreement and politeness words
from a fixed list ("ja", "passt", "einverstanden", "bitte", "danke", "so", "das" ...),
with at least one agreement word, no digit and no question mark. Anything else in it
(a date, a day, a week, a month, a quantity, an address, "aber", "nur", "ohne",
"however" ...) is substance the summary does not show, so the answer is no plain
agreement, even when it repeats the summary's own day ("Ja, Freitag passt").

The parts that are taken away:
- Greeting: a greeting word at the very start ("Hallo", "Guten Tag", "Sehr geehrte",
  "Liebe", "Hi", "Dear" ...) up to the first comma or line break when that stretch has
  at most six words and no digit (it then holds only a name); otherwise just the
  greeting word.
- Closing and signature: a closing formula ("Mit freundlichen Grüßen", "Viele Grüße",
  "Gruß", "MfG", "LG", "Best regards", "Regards", "Cheers" ...) at the start of a line,
  after a sentence mark (. , ! ; :) or after "und"/"and"; a line that is only thanks
  ("Danke", "Vielen Dank!", "Thanks") with more lines below it; a "-- " line; or a
  mail app's footer line ("Gesendet von meinem iPhone", "Sent from my phone"). What
  follows on the closing's own line may only be a name: at most four words, letters
  only. The lines below it are the signature block: at most ten non-empty lines, which
  may hold names, a company, a street, a postcode and phone numbers (digits are fine
  there), but no "P.S.", no question mark, no "bitte"/"please", no contrast, condition
  or negation word, no date, weekday, month or relative day, and no order or waste
  word (Container, Mulde, Stück, Deckel, Holz, Bauschutt ...). A signature that breaks
  these rules makes the whole answer no plain agreement. Digits before the closing
  always reject. A name without a closing formula ("Ja, passt.\nAnna Beispiel") is not
  recognised as a signature and so rejects.

When the backstop rejects the model's `confirm`, the answer is `unclear` if it asks
something (a question mark) and otherwise `change` when it carries a change signal
(a digit, date, day, week, month, relative day, quantity, order word, address, or a
contrast or change word: aber, allerdings, jedoch, sondern, außer, ohne, statt,
anstatt, nur, lieber, doch, erst, but, however, except, instead, only, rather ...);
the agent then reads the mail for new details and sends a new summary. Otherwise
(a condition such as falls, wenn, sofern, if, unless, a reservation, a negation, or
simply an unknown word) it is `unclear` and the agent asks again. Rejecting is always
the safe side: it only means another summary or question, or a hand-over. Nothing here
can turn another answer into `confirm`, and Knowledge Entries play no part in it.

Known limits: the abbreviation "So." (Sonntag) cannot be told from "so" ("Passt so.");
"so" is allowed. A signature block is checked against the word lists above, not read:
a word in it that no list holds passes as part of a name or company, and opening hours
written out ("Montag bis Freitag") make an otherwise plain agreement reject.
"""

from __future__ import annotations

import re
import unicodedata

INTENTS = ("confirm", "decline", "change", "unclear")

# Words that agree. At least one must be in the answer. Casefolded (ß is "ss").
_AGREEMENT = frozenset(
    """
    ja jawohl jap jep jo yes yep yeah yup einverstanden passt passend bestätigt bestätige
    bestätigen ok okay okey oki gerne gern richtig korrekt stimmt genau perfekt
    prima super klar ordnung top gut wunderbar toll ausführen bestellen beauftragen
    sure agreed agree confirmed confirm correct fine great good alright absolutely proceed
    """.split()
)
# Politeness and filler words that may stand beside an agreement and add nothing.
_FILLER = frozenset(
    """
    bitte danke dank vielen herzlichen herzlich besten lieben schön schönen recht sehr
    so das dies es ist sind alles in wir ich uns mir ihnen euch machen mach auch dann
    damit und hiermit wie besprochen angeboten vorgeschlagen beschrieben zusammengefasst
    angegeben aufgeführt die der den dem bestellung auftrag angaben zusammenfassung
    vorschlag alle klingt hört sich an
    thanks thank you please the that this it is works work for sounds go ahead looks all
    right many much very as discussed proposed described summarised summarized we i me us
    with and also order summary
    """.split()
)
_ALLOWED = _AGREEMENT | _FILLER

_GREETING = re.compile(
    r"^\s*(hallo|hi|hey|moin|servus|guten\s+(?:tag|morgen|abend)|sehr\s+geehrte[rs]?"
    r"|liebe[rs]?|hello|dear|good\s+(?:morning|afternoon|evening))\b"
)
_CLOSINGS = (
    r"mit\s+freundlichen\s+grüssen|mit\s+freundlichem\s+gruss|freundliche\s+grüsse"
    r"|freundlichen\s+gruss|viele\s+grüsse|beste\s+grüsse|liebe\s+grüsse"
    r"|herzliche\s+grüsse|schöne\s+grüsse|grüsse|gruss|mfg|lg|vg|bg|best\s+regards"
    r"|kind\s+regards|warm\s+regards|regards|best\s+wishes|cheers|yours\s+sincerely"
    r"|sincerely"
)
_CLOSING = re.compile(r"(?:^|[.,!;:]|\bund\b|\band\b)\s*(?P<closing>" + _CLOSINGS + r")\b")
_THANKS_LINE = re.compile(
    r"(?:vielen\s+|herzlichen\s+|besten\s+)?(?:dank|danke)(?:\s+schön|\s+sehr)?"
    r"|(?:many\s+)?thanks?(?:\s+you)?(?:\s+very\s+much)?"
)
# "-- ", or a mail app's footer ("Gesendet von meinem iPhone", "Sent from my phone").
_SIGNATURE_DELIMITER = re.compile(
    r"--\s*|(?:gesendet|gesandt)\s+(?:von|mit)\s+meinem\s+[\w ]+|sent\s+from\s+my\s+[\w ]+"
    r"|von\s+meinem\s+[\w ]+\s+gesendet"
)
_NAME_AFTER_CLOSING = re.compile(r"[\s,.:;!-]*(?:[^\W\d_]+(?:[-.][^\W\d_]+)*\.?[\s,]*){0,4}[.!]?")
MAX_SIGNATURE_LINES = 10

# --- signals, matched on casefolded text ---------------------------------------------
_DATE = (
    r"\d{1,2}\.\s?\d{1,2}\.|\d{4}-\d{2}-\d{2}|\b(?:montag|dienstag|mittwoch|donnerstag"
    r"|freitag|samstag|sonntag|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
    r"|januar|februar|märz|maerz|april|mai|juni|juli|august|september|oktober|november"
    r"|dezember|january|february|march|june|july|october|december|heute|morgen"
    r"|übermorgen|uebermorgen|nächste\w*|naechste\w*|kommende\w*|woche\w*|kw|später"
    r"|spaeter|früher|frueher|today|tomorrow|week\w*|next|later|earlier)s?\b"
)
_CONTRAST = (
    r"\b(?:aber|allerdings|jedoch|sondern|ausser|außer|ohne|statt|anstatt|nur|lieber"
    r"|doch|erst|anders|sonst|but|however|except|instead|only|rather|without|different\w*"
    r"|otherwise)\b"
)
_CONDITION = r"\b(?:falls|wenn|sofern|vorbehalt\w*|vielleicht|eventuell|if|unless|maybe|perhaps)\b"
_NEGATION = r"\b(?:nicht|nein|nee|kein\w*|not|no|never)\b"
_ORDER_WORD = (
    r"\b(?:container\w*|mulde\w*|stück|stk|deckel\w*|abroll\w*|absetz\w*|tonne\w*|lid"
    r"|lids|holz|bauschutt|grünschnitt|sperrmüll|erdaushub|boden|mischabfall|baumischabfall"
    r"|schrott|metall|papier|pappe|gips|beton|abfall|müll|asbest|dämm\w*)\b"
)
_CHANGE = re.compile(
    "|".join(
        [
            r"\d",
            _DATE,
            _CONTRAST,
            _ORDER_WORD,
            r"\b(?:mo|di|mi|do|fr|sa|so|mon|tue|wed|thu|fri|sat|sun|jan|feb|mär|mrz|apr"
            r"|jun|jul|aug|sep|sept|okt|oct|nov|dez|dec)\.",
            r"\b(?:jan|feb|apr|aug|sep|sept|oct|nov|dec)\b",
            r"\b(?:zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn|elf|zwölf|eine?|two"
            r"|three|four|five|six|seven|eight|nine|ten|larger|smaller|grösser\w*"
            r"|kleiner\w*)\b",
            r"\b(?:änder\w*|aender\w*|verschieb\w*|verleg\w*|tausch\w*|change\w*|move"
            r"|swap|replace)\b",
            r"\w*(?:strasse|str\.|weg|platz|allee|gasse|baustelle|adresse|address|street"
            r"|road)\b",
        ]
    )
)
_SIGNATURE_FLAG = re.compile(
    "|".join(
        [
            r"\?",
            r"(?:^|\s)p\.?\s?s\b",
            r"\b(?:bitte|please)\b",
            _DATE,
            r"\b\d{1,2}[./]\d{1,2}\b",  # 15.03, 15/03
            r"\b(?:uhr|h)\b",  # 8 Uhr
            r"\b(?:mo|di|mi|do|fr|sa)\b\.?",  # weekday abbreviations ("so" is a word)
            _CONTRAST,
            _CONDITION,
            _NEGATION,
            _ORDER_WORD,
        ]
    )
)


def _normalise(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _split_signature(text: str) -> tuple[str, bool]:
    """The text before the closing (or all of it), and whether what follows the
    closing is a valid closing name and signature block (True when there is none)."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        stripped = line.strip()
        if _SIGNATURE_DELIMITER.fullmatch(stripped):
            return "\n".join(lines[:i]), _signature_ok("", lines[i + 1 :])
        match = _CLOSING.search(line)
        if match:
            body = "\n".join([*lines[:i], line[: match.start("closing")]])
            return body, _signature_ok(line[match.end("closing") :], lines[i + 1 :])
        rest = [later for later in lines[i + 1 :] if later.strip()]
        if i > 0 and rest and _THANKS_LINE.fullmatch(stripped.rstrip("!. ")):
            return "\n".join(lines[: i + 1]), _signature_ok("", lines[i + 1 :])
    return text, True


def _signature_ok(after_closing: str, block: list[str]) -> bool:
    if not _NAME_AFTER_CLOSING.fullmatch(after_closing):
        return False
    lines = [line for line in [after_closing, *block] if line.strip()]
    if len(lines) > MAX_SIGNATURE_LINES:
        return False
    return not any(_SIGNATURE_FLAG.search(line) for line in lines)


def _without_greeting(body: str) -> str:
    match = _GREETING.match(body)
    if not match:
        return body
    rest = body[match.end() :]
    end = re.search(r"[,\n!]", rest)
    if end:
        stretch = rest[: end.start()]
        if (
            len(stretch.split()) <= 6
            and not re.search(r"\d", stretch)
            and not _CHANGE.search(stretch)
            and not _SIGNATURE_FLAG.search(stretch)
        ):
            return rest[end.end() :]  # the greeting with the name after it
    return rest  # only the greeting word: what follows it is checked as the answer


def _words_agree(body: str) -> bool:
    if "?" in body:
        return False
    words = re.findall(r"\w+", body)
    return (
        any(word in _AGREEMENT for word in words)
        and all(word in _ALLOWED for word in words)  # a digit is never an allowed word
    )


def is_plain_agreement(text: str | None) -> bool:
    """Whether the Sender's text is an agreement and nothing else (see module docs)."""
    body, signature_ok = _split_signature(_normalise(text or ""))
    return signature_ok and _words_agree(_without_greeting(body))


def checked_intent(model_intent: str, text: str | None) -> str:
    """The model's intent, except that `confirm` must pass is_plain_agreement."""
    intent = model_intent if model_intent in INTENTS else "unclear"
    if intent != "confirm" or is_plain_agreement(text):
        return intent
    normalised = _normalise(text or "")
    body, signature_ok = _split_signature(normalised)
    considered = body if signature_ok else normalised
    if "?" in considered:
        return "unclear"
    return "change" if _CHANGE.search(considered) else "unclear"
