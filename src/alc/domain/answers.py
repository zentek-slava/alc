"""A deterministic backstop for the Sender's answer to a summary. Pure: no I/O.

The language model classifies the answer (confirm, decline, change, unclear). A
confirmation finalises an order, so the model's `confirm` is accepted only when the
Sender's own text (quoted text already removed) is also a plain agreement here. The
check is structural, and nothing is taken away unchecked. What is left after taking
away the greeting, the closing formula and the signature block below it must consist
only of agreement and politeness words from a fixed list ("ja", "passt",
"einverstanden", "bitte", "danke", "so", "das" ...), with at least one agreement word,
no digit, no question mark and no question in verb-first form. Anything else in it (a
date, a day, a week, a month, a quantity, an address, "aber", "nur", "ohne", "however"
...) is substance the summary does not show, so the answer is no plain agreement, even
when it repeats the summary's own day ("Ja, Freitag passt").

A question is never an agreement: a "?" anywhere, or a verb-first question at the start
of the answer or of any sentence, clause or line in it ("Ist das so richtig", "Passt
das so", "Stimmt das", "Kann man das so machen", "Is that correct"). "Ist so richtig."
and "Passt so." are statements.

The parts that are taken away, and what they may hold:
- Greeting: a greeting word at the very start ("Hallo", "Guten Tag", "Sehr geehrte",
  "Liebe", "Hi", "Dear" ...) with the stretch up to the first comma, "!" or line break,
  when that stretch has at most six words and every one is a salutation word (Frau,
  Herr, Dr., Damen und Herren, zusammen, Team ...) or a name word: capitalised (or an
  initial or title) and in none of the vocabularies (change, cancellation, amount,
  unit, delivery, date, order or waste word, condition, negation, request). Otherwise
  only the greeting word goes, and the stretch is read as part of the answer, which
  then rejects ("Hallo Frau Muster stornieren, passt so").
- Closing and signature: a closing formula ("Mit freundlichen Grüßen", "Viele Grüße",
  "Gruß", "MfG", "LG", "Best regards", "Regards", "Cheers" ...) at the start of a line,
  after a sentence mark (. , ! ; :) or after "und"/"and"; a line that is only thanks
  ("Danke", "Vielen Dank!", "Thanks") with more lines below it; a "-- " line; or a
  mail app's footer line ("Gesendet von meinem iPhone", "Sent from my phone"). What
  follows on the closing's own line may only be one to four name words. Each of the
  at most ten lines below (or each part of a line between "|", "·", "," or ";") must
  have one of these shapes: one to four name words (optionally after "i. A." and with a
  role in brackets), role or department words (Polier, Bauleitung, Disposition,
  Geschäftsführerin ...), a company (capitalised words with a legal form: GmbH, AG,
  KG, & Co. ...), a contact (a phone or fax number with or without its label, an
  e-mail address, a web address), an address (street + house number, "Am Hafen 3",
  postcode + town) or a register entry (Amtsgericht, HRB, USt-IdNr.). Any other line
  (a verb, a cancellation, a quantity, a unit, an order word, a delivery instruction,
  a question, a free sentence) makes the whole answer no plain agreement. Digits
  before the closing always reject. A name without a closing formula ("Ja,
  passt.\nAnna Beispiel") is not recognised as a signature and so rejects.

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
"so" is allowed. A capitalised word in a greeting or signature that no vocabulary holds
passes as a name ("Gruß\nMax\nKrankenwagen" is accepted); a name written in lower case
or all capitals ("hallo anna", "MAX MUSTER") is not recognised and makes the answer
reject; opening hours written out ("Montag bis Freitag") in a signature reject too.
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


_CANCEL = r"\b(?:stornier\w*|storno\w*|absag\w*|abgesagt|abbestell\w*|cancel\w*|annul\w*)\b"
# Quantities, units, sizes and delivery instructions: a change whatever stands around it.
_AMOUNT = (
    r"\b(?:menge\w*|anzahl|größe\w*|grösse\w*|groesse\w*|kubik\w*|cbm|m³|m3|liter\w*|ltr"
    r"|tonnen?|stück\w*|doppel\w*|verdoppel\w*|dreifach\w*|halb\w*|quantity"
    r"|size|double|twice|half|skips?|bins?)\b"
)
_DELIVERY = (
    r"\b(?:liefer\w*|anliefer\w*|abhol\w*|abgeb\w*|abstell\w*|aufstell\w*|stellen|melden"
    r"|meldet|pförtner\w*|pfoertner\w*|tor|einfahrt\w*|zufahrt\w*|zugang\w*|hinten|vorne"
    r"|vorher|vormittag\w*|nachmittag\w*|abends?|morgens|früh|frueh|deliver\w*|drop|gate"
    r"|pick\w*)\b"
)
_CHANGE_EXTRA = re.compile("|".join([_CANCEL, _AMOUNT, _DELIVERY]))
# A question in verb-first form, with or without a question mark: "Ist das so richtig",
# "Passt das so", "Kann man das so machen", "Is that correct". Checked at the start of
# the answer and of every sentence, clause or line in it.
_QUESTION = re.compile(
    r"(?:^|[.!?;,:\n])\s*(?:ja|ok|okay|yes)?[\s,.!]*"
    r"(?:ist|sind|passt|stimmt|geht|klappt|kommt|kann|können|könnte|könnten|soll|sollen"
    r"|sollte|wäre|wären|hätte|hätten|hat|haben|habe|darf|dürfen|muss|müssen|wird|werden"
    r"|reicht|bleibt|is|are|does|do|can|could|should|would|will|shall)"
    r"\s+(?:das|es|sie|ich|wir|man|der|die|dies|dieser|diese|alles|this|that|it|we|i"
    r"|you|everything)\b(?!\s+(?:ist|sind|passt|stimmt)\b)"
)
# "Ist so richtig." is a statement: "so" after the verb is a question only when a
# subject follows ("Ist so das richtig" is not German either way).
_STATEMENT_SO = re.compile(r"(?:^|[.!?;,:\n])\s*(?:ja|ok)?[\s,.!]*ist\s+so\b")

# --- greeting and signature: what may stand there -------------------------------------
_SALUTATION_WORDS = frozenset(
    """
    frau herr herrn hr fr dr prof dipl ing damen herren und zusammen team kollegen
    kollegin kollege kolleginnen alle allerseits liebe lieber liebes geehrte geehrter
    geehrtes sehr mr mrs ms miss sir madam all everyone
    """.split()
)
_TITLE = r"(?:Dr|Prof|Dipl|Ing|Hr|Fr|Mr|Mrs|Ms)\.?"
_NAME_TOKEN = re.compile(
    r"(?:[A-ZÄÖÜ][a-zäöüßéèáàóòúùçñ']+(?:-[A-ZÄÖÜ][a-zäöüßéèáàóòúùçñ']+)*|[A-ZÄÖÜ]\.|"
    + _TITLE
    + r")"
)
# Role, department and company words a signature line may carry.
_ROLE_WORDS = frozenset(
    """
    polier polierin bauleiter bauleiterin bauleitung geschäftsführer geschäftsführerin
    geschäftsführung inhaber inhaberin disposition dispo disponent disponentin einkauf
    buchhaltung verwaltung sekretariat assistenz assistent assistentin projektleiter
    projektleiterin projektleitung vorarbeiter vorarbeiterin kundenservice vertrieb
    technik leitung leiter leiterin mitarbeiter mitarbeiterin sachbearbeiter
    sachbearbeiterin architekt architektin büro office team abteilung niederlassung
    zentrale filiale site manager director head of sales purchasing accounting
    """.split()
)
_LEGAL = re.compile(
    r"(?:^|\s)(?:GmbH|mbH|AG|KG|KGaA|OHG|GbR|UG|SE|e\.\s?K\.|e\.\s?V\.|Ltd\.?|Inc\.?|LLC"
    r"|Co\.|&|\+)(?=\s|$|,)",
)
_COMPANY_CONNECTOR = frozenset("und & + von der die des für fur and of the".split())
_PREFIX = re.compile(r"^(?:i\.\s?A\.|i\.\s?V\.|ppa\.|p\.\s?p\.)\s*", re.IGNORECASE)
_PHONE_VALUE = r"(?:\+|00)?[\d(][\d \t/().-]{4,}\d"
_EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
_URL = r"(?:https?://|www\.)\S+|[\w-]+(?:\.[\w-]+)*\.(?:de|com|net|org|eu|example|invalid|test)(?:/\S*)?"
_CONTACT = re.compile(
    r"(?:(?:tel(?:efon)?|fon|phone|mobil(?:e)?|mob|handy|fax|cell|direkt|durchwahl)\.?"
    rf"\s*[:.]?\s*{_PHONE_VALUE}"
    rf"|(?:e-?mail|mail)\s*[:.]?\s*{_EMAIL}|{_EMAIL}"
    rf"|(?:web|internet|homepage|website)?\s*[:.]?\s*(?:{_URL})"
    rf"|{_PHONE_VALUE})",
    re.IGNORECASE,
)
_STREET_SUFFIX = (
    r"(?:straße|strasse|str\.|weg|allee|platz|ring|gasse|damm|ufer|chaussee|steig|pfad"
    r"|markt|hof|graben|berg)"
)
_HOUSE = r"\d{1,4}(?:\s?[a-zA-Z])?(?:\s?[-/]\s?\d{1,4}(?:\s?[a-zA-Z])?)?"
_ADDRESS = re.compile(
    rf"(?:[A-ZÄÖÜ][^\W\d_]*{_STREET_SUFFIX}|(?:[A-ZÄÖÜ][^\W\d_]+[\s-]+)+{_STREET_SUFFIX}"
    rf"|(?:Am|An\s+der|An\s+den|Auf\s+der|Im|In\s+der|Zum|Zur|Hinter\s+der)\s+"
    rf"[A-ZÄÖÜ][^\W\d_]+(?:[\s-][A-ZÄÖÜ][^\W\d_]+)?)\s*{_HOUSE}"
    r"|(?:D-)?\d{5}\s+[A-ZÄÖÜ][^\W\d_]+(?:[\s-](?:an\s+der\s+|am\s+|im\s+)?[A-ZÄÖÜ(][^\W\d_)]+)*"
    r"|(?:Postfach|PF)\s+\d[\d\s]*",
)
_REGISTER = re.compile(
    r"(?:Amtsgericht\s+[A-ZÄÖÜ][^\W\d_]+(?:\s+[A-ZÄÖÜ][^\W\d_]+)?\s*,?\s*)?(?:HRB|HRA)\s*\d+"
    r"|(?:USt-?Id(?:Nr)?\.?|Steuer-?Nr\.?)\s*:?\s*[A-Z]{0,2}\s?[\d/ ]+"
    r"|Amtsgericht\s+[A-ZÄÖÜ][^\W\d_]+",
    re.IGNORECASE,
)
# Words that never pass as a name, whatever their case: a change, a cancellation, an
# amount, a delivery instruction, a date, an order or waste word, a condition, a
# negation, a request.
_NOT_A_NAME = re.compile(
    "|".join(
        [
            _CANCEL,
            _AMOUNT,
            _DELIVERY,
            _DATE,
            _CONTRAST,
            _CONDITION,
            _NEGATION,
            _ORDER_WORD,
            r"\b(?:bitte|please|danke|thanks|auftrag\w*|bestell\w*|order\w*|statt\w*"
            r"|instead|änder\w*|aender\w*|verschieb\w*|verleg\w*|tausch\w*|change\w*"
            r"|zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn|elf|zwölf|eins|two|three"
            r"|four|five|six|seven|eight|nine|ten|anruf\w*|rufen|ruft|call|ja|nein|yes|no"
            r"|passt|ok|okay|ist|sind|sie|wir|ich|das|es|den|dem|des|ein\w*|beim|zum|zur"
            r"|am|im|an|auf|über|ueber|nach|für|fuer|bei|mit|to|the|a|an)\b",
        ]
    )
)


def _normalise(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _name_token(token: str) -> bool:
    """A word that can be part of a name: capitalised (or an initial or title) and in
    none of the vocabularies above."""
    token = token.strip(",.;:!")
    if not token:
        return True
    if re.fullmatch(_TITLE, token) or re.fullmatch(r"[A-ZÄÖÜ]\.?", token):
        return True
    return bool(_NAME_TOKEN.fullmatch(token)) and not _NOT_A_NAME.fullmatch(token.casefold())


def _name_words(text: str, *, roles: bool = False) -> bool:
    """1 to 4 name words (optionally after "i. A." and with a role in brackets)."""
    text = _PREFIX.sub("", text.strip().strip(",.;:!").strip())
    role = re.search(r"\(([^()]*)\)\s*$", text)
    if role:
        if not all(_role_word(w) for w in role[1].split()):
            return False
        text = text[: role.start()].strip()
    words = text.replace(",", " ").split()
    if not words:
        return True
    if not 1 <= len(words) <= 4 + (1 if roles else 0):
        return False
    return all(_name_token(w) or (roles and _role_word(w)) for w in words)


def _role_word(word: str) -> bool:
    w = word.strip(",.;:!()/").casefold()
    return w in _ROLE_WORDS or w in {"/", "-", "|", "&"}


def _company(text: str) -> bool:
    """Capitalised words with a legal form ("Beispiel Garten- und Landschaftsbau GmbH")."""
    if not _LEGAL.search(text):
        return False
    for word in re.split(r"\s+", text.strip()):
        w = word.strip(",.;:")
        if not w or _LEGAL.fullmatch(w) or _LEGAL.search(" " + w + " "):
            continue
        if w.casefold() in _COMPANY_CONNECTOR or re.fullmatch(r"[A-ZÄÖÜ][\w-]*-", w):
            continue
        if not (_name_token(w) or _role_word(w)):
            return False
    return True


def _signature_segment(segment: str) -> bool:
    segment = segment.strip()
    if not segment:
        return True
    return bool(
        _name_words(segment, roles=True)
        or all(_role_word(w) for w in segment.split())
        or _company(segment)
        or _CONTACT.fullmatch(segment)
        or (_ADDRESS.fullmatch(segment) and _town_ok(segment))
        or _REGISTER.fullmatch(segment)
    )


def _town_ok(segment: str) -> bool:
    """After a postcode only a town's name may follow ("12345 Musterstadt", not
    "12345 Musterstadt Lieferung")."""
    if not re.match(r"(?:D-)?\d{5}\s", segment):
        return True
    words = [w.strip("()") for w in segment.split()[1:]]
    return all(w.casefold() in {"an", "der", "am", "im"} or _name_token(w) for w in words)


def _signature_line(line: str) -> bool:
    """A signature line holds only names, roles, a company, contact and address shapes:
    each part between "|", "·", "•" or "," must be one of them."""
    line = line.strip().lstrip(">").strip()
    if _signature_segment(line):
        return True
    parts = re.split(r"\s*[|·•,;]\s*|\s{2,}|\t", line)
    return len(parts) > 1 and all(_signature_segment(p) for p in parts)


def _folded_with_index(line: str) -> tuple[str, list[int]]:
    """The casefolded line and, per folded character, its index in `line`."""
    out, index = [], []
    for i, ch in enumerate(line):
        for f in ch.casefold():
            out.append(f)
            index.append(i)
    return "".join(out), index


def _split_signature(text: str) -> tuple[str, bool]:
    """The text before the closing (or all of it), and whether what follows the closing
    is a valid closing name and signature block (True when there is none). `text` is in
    its original case (NFKC); the vocabularies are matched casefolded."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        folded, index = _folded_with_index(line)
        stripped = folded.strip()
        if _SIGNATURE_DELIMITER.fullmatch(stripped):
            return "\n".join(lines[:i]), _signature_ok("", lines[i + 1 :])
        match = _CLOSING.search(folded)
        if match:
            start = index[match.start("closing")] if match.start("closing") < len(index) else 0
            end = match.end("closing")
            after = line[index[end] :] if end < len(index) else ""
            body = "\n".join([*lines[:i], line[:start]])
            return body, _signature_ok(after, lines[i + 1 :])
        rest = [later for later in lines[i + 1 :] if later.strip()]
        if i > 0 and rest and _THANKS_LINE.fullmatch(stripped.rstrip("!. ")):
            return "\n".join(lines[: i + 1]), _signature_ok("", lines[i + 1 :])
    return text, True


def _signature_ok(after_closing: str, block: list[str]) -> bool:
    """What follows a closing formula on its own line may only be a name; every line
    below it must be a signature line (see _signature_line)."""
    if not _name_words(after_closing.strip(" \t,.:;!-")):
        return False
    lines = [line for line in block if line.strip()]
    if len(lines) + (1 if after_closing.strip() else 0) > MAX_SIGNATURE_LINES:
        return False
    for line in lines:
        if _SIGNATURE_FLAG.search(line.casefold()) and not _CONTACT.search(line):
            return False
        if not _signature_line(line):
            return False
    return True


def _without_greeting(body: str) -> str:
    """Takes away a greeting at the start and the names after it. The stretch up to the
    first comma, "!" or line break may hold only salutation words and name words;
    otherwise only the greeting word goes and the stretch is read as part of the answer."""
    folded, index = _folded_with_index(body)
    match = _GREETING.match(folded)
    if not match:
        return body
    rest = body[index[match.end()] :] if match.end() < len(index) else ""
    end = re.search(r"[,\n!]", rest)
    if end:
        stretch = rest[: end.start()]
        words = stretch.split()
        if len(words) <= 6 and all(
            w.strip(".").casefold() in _SALUTATION_WORDS or _name_token(w) for w in words
        ):
            return rest[end.end() :]  # the greeting with the name after it
    return rest  # only the greeting word: what follows it is checked as the answer


def _asks(body: str) -> bool:
    folded = body.casefold()
    if "?" in folded:
        return True
    return bool(_QUESTION.search(folded)) and not _STATEMENT_SO.search(folded)


def _words_agree(body: str) -> bool:
    if _asks(body):
        return False
    words = re.findall(r"\w+", _normalise(body))
    return (
        any(word in _AGREEMENT for word in words)
        and all(word in _ALLOWED for word in words)  # a digit is never an allowed word
    )


def is_plain_agreement(text: str | None) -> bool:
    """Whether the Sender's text is an agreement and nothing else (see module docs)."""
    original = unicodedata.normalize("NFKC", text or "")
    body, signature_ok = _split_signature(original)
    return signature_ok and _words_agree(_without_greeting(body.strip()))


def checked_intent(model_intent: str, text: str | None) -> str:
    """The model's intent, except that `confirm` must pass is_plain_agreement."""
    intent = model_intent if model_intent in INTENTS else "unclear"
    if intent != "confirm" or is_plain_agreement(text):
        return intent
    original = unicodedata.normalize("NFKC", text or "")
    body, signature_ok = _split_signature(original)
    considered = _normalise(body if signature_ok else original)
    if _asks(considered):
        return "unclear"
    if _CHANGE.search(considered) or _CHANGE_EXTRA.search(considered):
        return "change"
    return "unclear"
