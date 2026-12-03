"""A deterministic backstop for the Sender's answer to a summary. Pure: no I/O.

The language model classifies the answer (confirm, decline, change, unclear). A
confirmation finalises an order, so the model's `confirm` is accepted only when the
Sender's own text (quoted text already removed) is also a plain agreement here. The
check is a strict allowlist and biased to rejection: a wrong rejection costs one more
summary or question, a wrong acceptance a Confirmed order nobody agreed to. Nothing is
taken away unchecked; every region of the answer is read.

The answer is cut into regions: an optional greeting, the body, and an optional
closing with the signature block below it. Then:

1. Characters. Only Latin letters, ASCII digits, spaces, tabs, line breaks and ordinary
   punctuation (. , ! ; : ' ( ) / & + @ | · • _, hyphen, en and em dash, typographic
   apostrophe) may appear, in the body only . , ! ; : and the dashes, and a closed
   list of positive emoji and emoticons (👍 👌 🙂 😊 😀 😃 😄 😉 ☺ ✅ ✔ 🙏
   with an optional skin tone, ":-)", ":)", ";-)", ";)", ":-D", ":D"). Any
   other symbol or emoji ("👎", "❌", "%", "€", "*", "<", ">", a zero-width or
   soft-hyphen character, a line separator, a Cyrillic or Greek letter) rejects, and so
   does a "?" anywhere. Text is NFKC-normalised first (full-width letters, "②" → "2").
2. Body. Every word must come from a fixed list of agreement and politeness words
   ("ja", "passt", "einverstanden", "bitte", "danke", "so", "das" ...); no digit; "wie"
   and "as" only before a participle ("wie besprochen", "as discussed"); "So" with a
   capital (Sonntag) rejects. The body must assert agreement: an assertive word ("ja",
   "ok", "passt", "einverstanden", "richtig", "bestätigt" ...), or a verb of agreement
   ("bestätigen", "ausführen", "bestellen", "confirm", "agree", "proceed") with "ich",
   "wir", "I" or "we". A request ("Bitte bestätigen", "Bitte ausführen", "Please
   confirm") or a body without an agreement word rejects. A question rejects: a "?" or
   a verb-first question at the start of any sentence, clause or line ("Ist alles
   richtig so", "Passt das so", "Stimmt das", "Is that correct"). "Alles richtig so",
   "Ist so richtig." and "Passt so." are statements of agreement and pass.
3. Greeting ("Hallo", "Guten Tag", "Sehr geehrte", "Liebe", "Hi", "Dear" ...): it and
   the stretch after it up to the first comma, "!" or line break are taken away only
   when the stretch has at most six words, each a salutation word (Frau, Herr, Damen und
   Herren, zusammen, Team ...) or a name word (rule 6), and does not end in a title or
   salutation adjective ("Hallo lieber,", "Hallo Fr.,"). Otherwise nothing is taken
   away and the greeting is read as body text, which rejects ("Hallo Widerruf, ja").
4. Closing and signature. The signature block starts at a closing ("Mit freundlichen
   Grüßen", "Gruß", "MfG", "LG", "Best regards" ...) at the start of a line, after a
   sentence mark or after "und"/"and"; at a "-- " line; at a listed mail-app footer
   (rule 5); or, when there is none of these, after a line that is only thanks
   ("Danke", "Vielen Dank!") with more lines below. On the closing's own line only one
   to four name words, "aus" and a town or office ("Grüße aus Musterstadt", "aus dem
   Büro") or a second closing after "/" may follow. At most ten lines follow, and each
   line (or each part of it between "|", "·", "•", ",", ";", a spaced dash or wide spaces) must
   be one of: one to four name words (at most two initials, optionally after "i. A." and
   with a role in brackets); role or department words (Polier, Bauleitung, Disposition
   ...); a company (name words with a legal form: GmbH, AG, KG, eG, & Co. ..., no
   comma); a phone or fax number, an e-mail address or a web address (rule 7); a street
   address, a postcode with a town, a register entry or a post box (rule 7); a listed
   footer or a "-- " line.
5. Mail-app footers are accepted only as a whole line from a closed list of German and
   English device and app footers ("Gesendet von meinem iPhone", "Von meinem Samsung
   Galaxy Smartphone gesendet.", "Sent from my iPhone", "Gesendet mit der GMX Mail App",
   "Outlook für iOS beziehen" with its aka.ms link, whose code is read like a word ...;
   see _FOOTER_LINES and _OUTLOOK_FOOTER). A line that starts like a footer but holds
   anything more, or an unlisted footer, is read as answer or signature text and so
   rejects.
6. Vocabularies. Outside the body (which rule 2 holds to its own closed list), every
   token of every region (greeting names, closing names, signature names, company
   words, street and town words, register court and seat, e-mail and web-address
   labels and paths, the Outlook link code) is split at whitespace, hyphens, dots,
   slashes, underscores, "@", digits and camel-case joins, and each part is read
   against the vocabularies (_VOCABULARY): cancellation, refusal and negation, change,
   contrast, amount and unit, number word, order and waste word, delivery, date,
   weekday, month and time, condition, doubt and question word, request, absence, and
   the answer and closing words themselves. Entries match a whole part, a prefix, or a
   stem anywhere inside a compound, after casefolding with ä/ae, ö/oe, ü/ue, ß/ss and
   accents removed; a part with an umlaut is also read with ä as "a" ("Störno"). Any
   hit rejects ("Storno-Wunsch", "Liefer-Stopp", "Sofortstorno", "Terminänderung",
   "Kündigung", "Widerruf", "Abgelehnt", "Zwanzig", "stornieren.de"). A name word must
   be capitalised: a capital then lower case in each hyphen part, an initial, or a
   title (Dr., Prof., Dipl.-Ing. ...).
7. Digits are guilty unless proven part of one of these shapes; any other digit in
   any region rejects:
   - a phone or fax number, with or without a label (Tel, Telefon, Fon, Phone, Mobil,
     Handy, Fax, T, M, F ...): "+" or "00" and a country code and an area code, or "0"
     and an area code; then one subscriber block, two groups of 2 to 4 digits or three
     of 2 to 3 digits; an optional "-" extension; 7 to 15 digits in all. Never a number
     with dots or colons, without a leading 0 or + ("100000", "Tel 1234567"), with a
     date or time window anywhere in it ("+49 15 03 2026", "0049 15032026",
     "0800-1200") or with a four-digit extension that reads as a time ("-1530");
   - a house number (1 to 3 digits, an optional letter a to f, an upward range "9-11")
     directly after a street word that ends in a street suffix (straße, str., weg,
     allee, platz, gasse, ring, damm, ufer, chaussee, steig, stieg, pfad, markt, hof,
     graben, kamp, wall, zeile, deich, kai, berg), optionally after "Am", "An der",
     "Im", "Zum", "Zur" ...; a suffix alone is no street ("Im Hof 2", "Am Weg 2"),
     except Markt, Ring, Damm, Graben, Wall, Ufer, Deich, Kai after a preposition ("Am
     Markt 1"). "Zum Tor 2", "Zur Baustelle 2", "Am Hafen 3", "Musterstraße 15-3" reject;
   - a 5-digit postcode followed only by a town's name words, in a part that holds
     nothing else ("10000 Kilo" rejects: "Kilo" is a unit);
   - "HRB"/"HRA" with up to six digits (optionally after "Amtsgericht <Town>"), a German
     VAT number ("USt-IdNr." and "DE" with nine digits), or "Postfach" with up to six
     digits; none of them with a date or time window in it. A Steuer-Nr. is not
     accepted.

When the backstop rejects the model's `confirm`, the answer is `unclear` if it asks
something (a question mark) and otherwise `change` when it carries a change signal
(a digit, date, day, week, month, relative day, quantity, number word, order word,
address, a cancellation, or a contrast or change word: aber, allerdings, jedoch,
sondern, außer, ohne, statt, anstatt, nur, lieber, doch, erst, but, however, except,
instead, only, rather ...); the agent then reads the mail for new details and sends a
new summary. Otherwise (a condition such as falls, wenn, sofern, if, unless, a
reservation, a negation, a refusal, a request, a symbol or simply an unknown word) it is
`unclear` and the agent asks again. Nothing here can turn another answer into
`confirm`, and Knowledge Entries play no part in it.

Known limits, what still passes:
- a capitalised word that no vocabulary holds passes as a name in the greeting, after a
  closing, on a signature line, as a town after a postcode or "aus", and as a court or
  seat ("Gruß\nMax\nHausmeister", "Hallo Hausmeister, ja", "12345 Hausmeister");
- a vocabulary word that is misspelt, written without its umlaut or broken into pieces
  that are no words ("Stronierung", "Kündgung", "Kundigung", "Stor-Niert", "Sto Rno");
- an unknown word ending in a street suffix before a house number passes as a street
  ("Am Werkhof 2", "Im Lagerweg 3", "Torweg 3");
- a digit string in phone shape passes as a phone number whatever it means ("Mobil:
  0151 0800 1200", "0103 2026"), and a date of six digits without separators
  ("150326") or a day and month ("Postfach 1503") inside a phone, register or post box
  number is not recognised;
- "Abbruch" and "Abriss" (trades: demolition) are not read as a cancellation; "so" in
  lower case is allowed in the body.
What rejects although it is harmless (safe side: another summary or question): a name
in lower case or all capitals ("hallo anna", "MAX MUSTER", "ABC Bau GmbH"); a first name
or surname equal to a vocabulary word ("Jan", "August", "Mai", "Freitag", "Zweig"); a
company or e-mail word from a vocabulary ("Muster Containerdienst GmbH",
"bestellung@..."); a company name with a lower-case word and no legal form
("Zimmermann Garten- und Landschaftsbau"); any digit in an e-mail or web
address; a Steuer-Nr.; "Postfach 10 12 34" (reads as a date); a phone number in more
groups than above or with a time-like four-digit extension; a signature of more than ten
lines; a disclaimer, opening hours or "Schönes Wochenende"; an unlisted mail-app footer;
"Bitte ausführen" or "So passt es" without an assertive word or subject.
"""

from __future__ import annotations

import re
import unicodedata

INTENTS = ("confirm", "decline", "change", "unclear")
MAX_SIGNATURE_LINES = 10

# --- body: the closed list of words an agreement may use ------------------------------
# Words that assert agreement on their own. Casefolded (ß is "ss").
_ASSERTIVE = frozenset(
    """
    ja jawohl jap jep jo yes yep yeah yup einverstanden passt passend bestätigt richtig
    korrekt stimmt genau perfekt prima super klar ordnung top gut wunderbar toll gerne
    gern ok okay okey oki sure agreed confirmed correct fine great good alright
    absolutely
    """.split()
)
# Verbs of agreement: they assert only with a subject ("ich bestätige", "we agree") or
# beside an assertive word ("Ja, bitte so ausführen"); alone they are a request.
_VERBAL = frozenset(
    "bestätige bestätigen ausführen bestellen beauftragen confirm agree proceed".split()
)
_SUBJECTS = frozenset("ich wir i we".split())
# Politeness and filler words that may stand beside an agreement and add nothing.
_FILLER = frozenset(
    """
    bitte danke dank vielen herzlichen herzlich besten lieben schön schönen recht sehr
    so das dies es ist sind alles in wir ich uns mir ihnen euch machen mach auch dann
    damit und hiermit die der den dem bestellung auftrag angaben zusammenfassung
    vorschlag alle klingt hört sich an
    thanks thank you please the that this it is works work for sounds go ahead looks all
    right many much very we i me us with and also order summary
    """.split()
)
# "wie" and "as" only before one of these ("wie besprochen", "as discussed").
_PARTICIPLES = frozenset(
    """
    besprochen angeboten vorgeschlagen beschrieben zusammengefasst angegeben aufgeführt
    discussed proposed described summarised summarized
    """.split()
)
_ALLOWED = _ASSERTIVE | _VERBAL | _FILLER

# Positive emoji (with an optional variation selector and skin tone) and emoticons.
_EMOJI = "👍👌🙂😊😀😃😄😉☺✅✔🙏"
_EMOJI_MODIFIERS = "️\U0001f3fb\U0001f3fc\U0001f3fd\U0001f3fe\U0001f3ff"
_EMOTICON = re.compile(r"(?<!\S)(?:[:;]-?\)+|:-?D)(?!\S)")
# Punctuation a line may hold at all, and the narrower set the body may hold.
_PUNCTUATION = set(".,!;:-\u2013\u2014'\u2019()/&+@|·•_")
_BODY_PUNCTUATION = set(".,!;:-\u2013\u2014")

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

# --- mail-app footers: a closed list of whole lines -----------------------------------
_DEVICES_DE = (
    "iphone ipad handy smartphone mobiltelefon android mobilgerät tablet galaxy "
    "samsung-mobiltelefon"
).split()
_DEVICES_EN = "iphone ipad phone mobile android smartphone galaxy blackberry tablet".split()
_FOOTER_LINES = {
    *(f"gesendet von meinem {d}" for d in _DEVICES_DE),
    *(f"von meinem {d} gesendet" for d in _DEVICES_DE),
    *(f"sent from my {d}" for d in _DEVICES_EN),
    "gesendet von meinem samsung galaxy smartphone",
    "von meinem samsung galaxy smartphone gesendet",
    "sent from my samsung galaxy smartphone",
    "sent from my mobile device",
    "gesendet von meinem android-gerät",
    "von meinem android-gerät gesendet",
    "gesendet von meinem huawei-smartphone",
    "sent from my huawei phone",
    *(
        f"gesendet mit der {app} mail app"
        for app in ("gmx", "web.de", "1&1", "telekom", "t-online", "freenet")
    ),
    "diese nachricht wurde von meinem android mobiltelefon mit gmx mail gesendet",
    "diese nachricht wurde von meinem android mobiltelefon mit web.de mail gesendet",
    "gesendet von mail für windows",
    "gesendet von mail für windows 10",
    "sent from mail for windows",
    "sent from mail for windows 10",
    "sent from yahoo mail for iphone",
    "sent from yahoo mail on android",
    "sent from outlook",
    "von outlook für ios gesendet",
    "von outlook für android gesendet",
    "sent from outlook for ios",
    "sent from outlook for android",
}
# Outlook's footers, optionally followed by their link on the same line.
_OUTLOOK_LINK = r"<?https://aka\.ms/[a-z0-9]{4,10}>?"
_OUTLOOK_FOOTER = re.compile(
    r"(?:outlook\s+für\s+(?:ios|android)\s+beziehen|holen\s+sie\s+sich\s+outlook\s+für"
    r"\s+(?:ios|android)|get\s+outlook\s+for\s+(?:ios|android))\s*(?:" + _OUTLOOK_LINK + r")?"
)


def _footer(line: str) -> bool:
    """A whole line that is exactly one listed mail-app footer (or Outlook's link)."""
    folded = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", line).casefold()).strip()
    folded = folded.rstrip(".").strip()
    if folded in _FOOTER_LINES:
        return True
    if not (_OUTLOOK_FOOTER.fullmatch(folded) or re.fullmatch(_OUTLOOK_LINK, folded)):
        return False
    link = re.search(r"aka\.ms/([a-z0-9]+)", folded)  # its code is read like any word
    return not link or (_clean(link[1]) and not _HIDDEN_DATE.search(link[1]))


def _delimiter(line: str) -> bool:
    return bool(re.fullmatch(r"--\s*", line.strip(" \t"))) or _footer(line)


# --- vocabularies ----------------------------------------------------------------------
# Matched per word part, after _fold (casefold, ä→ae, ö→oe, ü→ue, ß→ss, no accents).
# "*x*": x anywhere in the part (also inside a compound); "x*": the part starts with x;
# "*x": the part ends with x; "x": the whole part.
_VOCABULARY = {
    "cancellation": """
        *storn* *kuendig* *widerruf* *widerrief* *ruecktritt* *ruecktret* *zurueckzieh*
        *zurueckgezog* *zuruecknehm* *zurueckgenomm* *ruecknahm* *ruecksend* *absag*
        *abgesagt* *abbestell* *annull* *aufheb* *aufgehob* *abbrech* *abgebroch* *stopp*
        stop* halt *rueckgaengig* *verzicht* *erledigt* *hinfaellig* *entfaell* *entfall*
        *cancel* *revok* *revoc* *withdraw* *terminat* abort* void hold *nevermind*
        *rueckgab* *gestrichen* *streich* *verworf* *verwerf* obsolet* *ueberfluessig*
        *unnoetig* *unnecessary* *geplatzt* nichtig *ungueltig* *aussetz* pause* *pausier*
        warte warten wartet wait* *aufschub* *aufschieb* *vertag* *postpon* *delay* *defer*
        *reschedul* einstell* *eingestellt* *unterbrech* *unterbroch*
        """,
    "absence": """
        *urlaub* *ferien* krank* *abwesen* vacation* holiday* absent* out
        """,
    "refusal": """
        *ablehn* *abgelehn* *verweiger* *reject* *refus* *declin* *unerwuenscht*
        nein nee noe nope no not never none nicht nichts nie niemals nix kein*
        *falsch* wrong fehler* irrtum error* mistake* *inkorrekt* *unrichtig* incorrect*
        verkehrt
        """,
    "change": """
        *aender* anders* *verschieb* *verschob* *verleg* *tausch* *umstell* *umgestell*
        *umbuch* *korrigier* *korrektur* *ersetz* *ersatz* *wechsel* statt* anstatt*
        *stattdessen* *instead* *change* *swap* *replac* move* moving *modif* *amend*
        updat* *adjust* alter* wieder zurueck* neu neue neuer neues neuen new mehr
        weniger more less extra *zusaetzlich* *additional* plus minus noch weitere*
        weiterer another ausserdem zudem ferner also *nachtrag* *nachbestell*
        """,
    "contrast": """
        aber allerdings jedoch sondern ausser ohne nur sonst doch erst lieber but however
        except* only without otherwise different* rather
        """,
    "amount": """
        menge* anzahl* *groesse* groesser* kleiner* *kubik* cbm qm *liter* ltr tonne*
        *tonnen* kilo* kg gramm *meter *stueck* stk *doppel* *dreifach* *zweifach*
        *vierfach* halb* *haelfte* *quantit* size* double* twice half triple* amount*
        volum* palette* sack euro eur preis* kosten* price* cost* rabatt* rechnung*
        *pauschal* skip* bin bins leer voll *randvoll* paar pair couple beide* both
        """,
    "number": """
        eins zwei* drei* vier* fuenf* sechs* sieben* acht* neun* zehn* elf elfmal zwoelf*
        einmal *zwanzig*
        *dreissig* *vierzig* *fuenfzig* *hundert* *tausend* dutzend ein eine einen einem
        einer eines one two three four five six seven eight nine ten eleven twelve
        twenty hundred* thousand* dozen erste* zweite* dritte* vierte* fuenfte* sechste*
        siebte* achte* neunte* zehnte* first second third
        """,
    "order": """
        container* *container *mulde* *deckel* *abroll* *absetz* holz *altholz
        *bauschutt* *schutt *gruenschnitt* *sperrmuell* *hausmuell* *erdaushub* *aushub*
        *mischabfall* *abfall* muell boden erde kies *schrott* metall metalle papier
        pappe gips beton *asbest* *daemm* lid lids waste* rubbish debris dumpster*
        *auftrag* *auftraeg* *bestell* order* position* artikel* avv material*
        """,
    "delivery": """
        *liefer* *abhol* *abgeb* *abgab* *abstell* *aufstell* stellen stellt melden meldet
        *pfoertner* tor tore *einfahrt* *zufahrt* zugang* *anfahrt* hinten vorne vorn
        hinter vorher nachher *vormittag* *nachmittag* abend* *morgens* frueh* spaet*
        deliver* drop* gate pick* *baustelle* *adresse* *address* *anschrift* *standort*
        *parkplatz* *lagerplatz* *stellplatz* *innenhof* *hinterhof* rampe lager ecke
        *fahrer* fahr* bring* *schick* holen kommen kommt komm *zustell* *versand*
        *versend*
        """,
    "date": """
        *montag* *dienstag* *mittwoch* *donnerstag* *freitag* *samstag* *sonntag*
        *sonnabend* *monday* *tuesday* *wednesday* *thursday* *friday* *saturday*
        *sunday* *wochenend* *werktag* *feiertag* mo di mi do fr sa so mon tue tues wed
        thu thur thurs fri sat sun *januar* *februar* *maerz* marz april* mai juni juli
        august* *september* *oktober* *november* *dezember* *january* *february* march*
        june july *october* *december* jan feb mar apr jun jul aug sep sept okt oct nov
        dez dec heute morgen* *uebermorgen* gestern naechst* kommend* *woche* kw
        *kalenderwoche* *monat* month* jahr* year* *datum* *termin* date dates time times
        uhr *uhrzeit* zeit *zeitfenster* *zeitraum* mittag* nacht* nachts today
        tomorrow tonight yesterday week* weekend next later earlier soon asap bald
        *sofort* eilig* eilt *dringend* *dringlich* urgent* *spaet* *frueher* umgehend*
        *unverzueglich* *schnellstmoeglich* zeitnah* schnell* immediately quickly rush
        bis until till ab from
        before after vor nach anfang* ende mitte *quartal* ostern* *weihnacht* silvester
        noon midnight morning* evening* afternoon*
        """,
    "condition": """
        falls wenn sofern *vorbehalt* vielleicht eventuell* evtl ggf gegebenenfalls
        sobald soweit *voraussetzung* *beding* *abhaengig* *vorlaeufig* tentativ*
        provisor* preliminary *unverbindlich* if unless maybe perhaps
        provided possibly probably wahrscheinlich* moeglich* *moeglichkeit* unklar*
        fraglich* *frage* question* unsicher* glaub* denke denken *vermut* ob wann wo
        warum wieso weshalb wer was welch* wie wieviel* how what when where why which who
        whom whether
        """,
    "request": """
        bitte bitten please pls plz *anruf* *rueckruf* *ruecksprache* ruft rufen rufe
        call* *callback* beachten* *achtung* hinweis* note notiz ps pps nb wichtig*
        important* danke dank thanks thank pruef* check* *kontaktier* *informier*
        """,
    "answer": """
        gruss gruesse mfg lg vg regards cheers
        ja jawohl yes ok okay passt stimmt einverstanden ist sind sie wir ich das es den
        dem des beim zum zur am im an auf ueber fuer bei mit to the
        """,
}


def _fold(word: str, *, umlaut_as_e: bool = True) -> str:
    """Casefolded (ß is "ss"), without accents; ä, ö, ü as ae, oe, ue (or as a, o, u)."""
    word = unicodedata.normalize("NFKC", word).casefold()
    if umlaut_as_e:
        word = word.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    word = unicodedata.normalize("NFKD", word)
    return "".join(ch for ch in word if not unicodedata.combining(ch))


_Stems = tuple[frozenset[str], tuple[str, ...], tuple[str, ...], tuple[str, ...]]


def _compile_vocabulary(*, umlaut_as_e: bool) -> _Stems:
    whole: set[str] = set()
    prefixes: list[str] = []
    suffixes: list[str] = []
    inner: list[str] = []
    for spec in _VOCABULARY.values():
        for entry in spec.split():
            stem = entry.strip("*")
            if not umlaut_as_e and re.search(r"ae|oe|ue", stem):
                continue  # an entry written with ae, oe, ue is read in the first pass
            if entry.startswith("*") and entry.endswith("*"):
                inner.append(stem)
            elif entry.endswith("*"):
                prefixes.append(stem)
            elif entry.startswith("*"):
                suffixes.append(stem)
            else:
                whole.add(stem)
    return frozenset(whole), tuple(prefixes), tuple(suffixes), tuple(inner)


# Each word part is read with ä as "ae" ("Kündigung", "Kuendigung"), and a part that
# holds an umlaut again with ä as "a" against the entries without one ("Störno").
_STEMS = (
    (True, _compile_vocabulary(umlaut_as_e=True)),
    (False, _compile_vocabulary(umlaut_as_e=False)),
)


def _parts(text: str) -> list[str]:
    """The letter runs of `text`, split at anything that is not a letter (whitespace,
    hyphens, dots, slashes, underscores, "@", digits) and at camel-case joins."""
    out, current = [], ""
    for ch in text:
        if ch.isalpha():
            if current and current[-1].islower() and ch.isupper():
                out.append(current)
                current = ""
            current += ch
        elif current:
            out.append(current)
            current = ""
    if current:
        out.append(current)
    return out


def _vocabulary_word(part: str) -> bool:
    has_umlaut = any(ch in "äöüÄÖÜ" for ch in unicodedata.normalize("NFKC", part))
    for umlaut_as_e, (whole, prefixes, suffixes, inner) in _STEMS:
        if not umlaut_as_e and not has_umlaut:
            continue
        w = _fold(part, umlaut_as_e=umlaut_as_e)
        if (
            w in whole
            or w.startswith(prefixes)
            or w.endswith(suffixes)
            or any(stem in w for stem in inner)
        ):
            return True
    return False


def _clean(text: str) -> bool:
    """No part of any token of `text` is in a vocabulary."""
    return not any(_vocabulary_word(p) for p in _parts(text))


# --- signals for the intent after a rejection, matched on casefolded text --------------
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
            r"|kleiner\w*|\w*zwanzig|\w*(?:dreissig|dreißig)|\w*hundert\w*|\w*tausend\w*)\b",
            r"\b(?:änder\w*|aender\w*|verschieb\w*|verleg\w*|tausch\w*|change\w*|move"
            r"|swap|replace)\b",
            r"\w*(?:strasse|str\.|weg|platz|allee|gasse|baustelle|adresse|address|street"
            r"|road)\b",
            r"\w*(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|termin)",
        ]
    )
)
_CANCEL = (
    r"\w*(?:stornier|storno|absag|abgesagt|abbestell|cancel|annul|kündig|kuendig|widerruf"
    r"|rücktritt|ruecktritt|rücknahm|ruecknahm|stopp)\w*"
)
# Quantities, units, sizes and delivery instructions: a change whatever stands around it.
_AMOUNT = (
    r"\b(?:menge\w*|anzahl|größe\w*|grösse\w*|groesse\w*|kubik\w*|cbm|m³|m3|liter\w*|ltr"
    r"|tonnen?|stück\w*|doppel\w*|verdoppel\w*|dreifach\w*|halb\w*|quantity|kilo\w*"
    r"|size|double|twice|half|skips?|bins?)\b"
)
_DELIVERY = (
    r"\w*(?:liefer|anliefer|abhol|abgeb|abstell|aufstell|pförtner|pfoertner|einfahrt"
    r"|zufahrt)\w*|\b(?:stellen|melden|meldet|zugang\w*|tor|hinten|vorne|vorher"
    r"|vormittag\w*|nachmittag\w*|abends?|morgens|früh|frueh|deliver\w*|drop|gate"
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
# A title or salutation adjective is followed by a name ("Hallo lieber Max", not
# "Hallo lieber," or "Hallo Fr.,"): "lieber" is also a contrast word, "Fr." a weekday.
_NEEDS_NAME = frozenset(
    """
    frau herr herrn hr fr dr prof dipl ing liebe lieber liebes geehrte geehrter geehrtes
    sehr mr mrs ms
    """.split()
)
_TITLE = re.compile(
    r"(?:Dr|Prof|Dipl|Ing|Mr|Mrs|Ms)\.?|Dipl\.?-(?:Ing|Kfm|Kffr|Betriebsw)\.?"
    r"|(?:M|B)\.\s?(?:Sc|A|Eng)\.?"
)
_ROLE_WORDS = frozenset(
    """
    polier polierin bauleiter bauleiterin bauleitung geschäftsführer geschäftsführerin
    geschäftsführung inhaber inhaberin disposition dispo disponent disponentin einkauf
    buchhaltung verwaltung sekretariat assistenz assistent assistentin projektleiter
    projektleiterin projektleitung vorarbeiter vorarbeiterin kundenservice vertrieb
    technik leitung leiter leiterin mitarbeiter mitarbeiterin sachbearbeiter
    sachbearbeiterin architekt architektin büro office team abteilung niederlassung
    zentrale filiale prokurist prokuristin oberbauleiter oberbauleiterin kalkulation
    technischer technische kaufmännischer kaufmännische site manager director head of
    sales purchasing accounting project
    """.split()
)
_ROLE_CONNECTORS = frozenset("der des und / - &".split())
_LEGAL = re.compile(
    r"(?:^|\s)(?:GmbH|gGmbH|mbH|mbB|AG|KG|KGaA|OHG|GbR|UG|SE|eG|e\.\s?G\.|PartG|e\.\s?K\."
    r"|e\.\s?V\.|Ltd\.?|Inc\.?|LLC"
    r"|Co\.|&|\+)(?=\s|$|,)",
)
_COMPANY_CONNECTOR = frozenset("und & + von der die des für fur and of the".split())
_PREFIX = re.compile(r"^(?:i\.\s?A\.|i\.\s?V\.|ppa\.|p\.\s?p\.)\s*", re.IGNORECASE)

# Phone and fax numbers: "+" and a country code (or "00" and one) or "0" and an area
# code, then one subscriber block (or two short groups) and an optional "-" extension.
_PHONE_LABEL = (
    r"(?:Tel(?:efon)?|Telefax|Fon|Phone|Mobil(?:e)?|Mob|Handy|Fax|Cell|Direkt(?:wahl)?"
    r"|Durchwahl|Zentrale|T|M|F)"
)
_PHONE = re.compile(
    rf"(?:{_PHONE_LABEL}\.?(?:\s?/\s?{_PHONE_LABEL}\.?)?\s*:?\s*)?"
    r"(?P<number>(?:(?:\+|00)\d{1,3}(?:\s?\(0\))?\s?\(?\d{1,5}\)?|\(?0\d{1,5}\)?)"
    r"(?:\s?[/-]\s?|\s)?(?:\d{3,10}|\d{2,4}\s\d{2,4}|\d{2,3}\s\d{2,3}\s\d{2,3})"
    r"(?:\s?-\s?\d{1,4})?)",
    re.IGNORECASE,
)
# A date or a time window anywhere in an accepted digit string ("+49 15 03 2026",
# "0049 15032026", "0800-1200", "Postfach 15 03 26") makes it no phone, register or box
# number.
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_MONTH = r"(?:0?[1-9]|1[0-2])"
_HIDDEN_DATE = re.compile(
    rf"(?<!\d){_DAY}\s?[./\-\s]\s?{_MONTH}\s?[./\-\s]\s?(?:(?:19|20)\d{{2}}|\d{{2}})(?!\d)"
    r"|(?:0[1-9]|[12]\d|3[01])(?:0[1-9]|1[0-2])(?:19|20)\d{2}"
    r"|(?:19|20)\d{2}\s?[-./]\s?\d{1,2}\s?[-./]\s?\d{1,2}"
    r"|(?<!\d)(?:[01]?\d|2[0-3])[:.]?[0-5]\d\s?[-\u2013]\s?(?:[01]?\d|2[0-3])[:.]?[0-5]\d(?!\d)"
)
_TLD = r"(?:de|com|net|org|eu|at|ch|info|biz|io|example|invalid|test|co\.uk|uk|fr|nl|it|be)"
_LABEL = r"[^\W\d_]+(?:-[^\W\d_]+)*"
_EMAIL = re.compile(
    r"(?:E-?Mail|Mail|Email|E)?\s*:?\s*"
    rf"[^\W\d_]+(?:[._+-][^\W\d_]+)*@{_LABEL}(?:\.{_LABEL})*\.{_TLD}",
    re.IGNORECASE,
)
_URL = re.compile(
    r"(?:(?:Web|Internet|Homepage|Website|Url)\s*:?\s*)?(?:https?://)?(?:www\.)?"
    rf"{_LABEL}(?:\.{_LABEL})*\.{_TLD}(?:/[^\W\d_]+(?:-[^\W\d_]+)*)*/?",
    re.IGNORECASE,
)

_STREET_SUFFIXES = (
    "straße strasse str. str weg allee platz gasse ring damm ufer chaussee steig stieg "
    "pfad markt hof graben kamp wall zeile deich kai berg"
).split()
# A suffix word that may stand alone after a preposition ("Am Markt 1", "Am Ring 5").
_STREET_ALONE = frozenset("markt ring damm graben wall ufer deich kai".split())
_STREET_PREPOSITION = (
    r"(?:Am|An\s+der|An\s+den|An\s+dem|Auf\s+der|Auf\s+dem|Auf\s+den|Im|In\s+der"
    r"|In\s+den|Zum|Zur|Unter\s+den|Vor\s+dem)"
)
_HOUSE = r"(?P<house>\d{1,3})(?:\s?[a-fA-F])?(?:\s?-\s?(?P<to>\d{1,3})(?:\s?[a-fA-F])?)?"
_STREET_ADDRESS = re.compile(
    rf"(?:(?P<prep>{_STREET_PREPOSITION})\s+)?(?P<street>[^\W\d_][^\d,]*?)\s*{_HOUSE}"
)
_POSTCODE = re.compile(r"(?:D-\s?)?\d{5}\s+(?P<town>[^\d]+)")
_TOWN_CONNECTORS = frozenset("am an der im in ob bei".split())
_POST_BOX = re.compile(r"(?:Postfach|PF)\s+(?P<number>\d{1,3}(?:\s?\d{2,3}){0,2})")
_TOWN_WORDS = r"[^\W\d_][^\W\d_.-]*(?:-[^\W\d_]+)*(?:\s+[^\W\d_(][^\W\d_()]*\)?){0,4}"
_REGISTER = re.compile(
    r"(?:(?:Registergericht|Handelsregister)\s*:?\s*)?"
    rf"(?:Amtsgericht\s+(?P<court>{_TOWN_WORDS})\s*,?\s*)?(?:HRB|HRA)\s?\d{{1,6}}(?:\s[A-Z])?"
    rf"|(?:Registergericht\s*:?\s*)?Amtsgericht\s+(?P<court_only>{_TOWN_WORDS})"
    r"|(?:USt-?IdNr\.?|USt\.?-?Id\.?(?:-?Nr\.?)?|UID|VAT(?:\s?ID|\s?No\.?)?)\s*:?\s*DE\s?\d{9}"
    rf"|Sitz(?:\s+der\s+Gesellschaft)?\s*:\s*(?P<seat>{_TOWN_WORDS})"
)


def _normalise(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _name_token(token: str) -> bool:
    """A word that can be part of a name: a capital then lower case (each part of a
    hyphenated name), an initial or a title, and no part in any vocabulary."""
    token = token.strip(",;:!")
    if not token:
        return True
    if _TITLE.fullmatch(token) or (re.fullmatch(r"[^\W\d_]\.?", token) and token[0].isupper()):
        return True
    token = token.rstrip(".")
    for part in token.split("-"):
        if len(part) < 2 or not part[0].isupper():
            return False
        if not all(ch.islower() or ch in "'\u2019" for ch in part[1:]):
            return False
        if _vocabulary_word(part):
            return False
    return True


def _name_words(text: str, *, roles: bool = False) -> bool:
    """1 to 4 name words (optionally after "i. A." and with a role in brackets)."""
    text = _PREFIX.sub("", text.strip().strip(",.;:!").strip())
    role = re.search(r"\(([^()]*)\)\s*$", text)
    if role:
        if not role[1].split() or not all(_role_word(w) for w in role[1].split()):
            return False
        text = text[: role.start()].strip()
    words = text.replace(",", " ").split()
    if not words:
        return True
    if not 1 <= len(words) <= 4 + (1 if roles else 0):
        return False
    if sum(bool(re.fullmatch(r"[^\W\d_]\.?", w)) for w in words) > 2:
        return False  # a word spelt out in initials ("N. I. C. H. T.")
    return all(_name_token(w) or (roles and _role_word(w)) for w in words)


def _role_word(word: str) -> bool:
    w = word.strip(",.;:!()").casefold()
    return w in _ROLE_WORDS or w in _ROLE_CONNECTORS


def _roles(text: str) -> bool:
    words = text.split()
    return (
        bool(words)
        and any(w.strip(",.;:!()").casefold() in _ROLE_WORDS for w in words)
        and all(_role_word(w) for w in words)
    )


def _company(text: str) -> bool:
    """Name words with a legal form ("Beispiel Garten- und Landschaftsbau GmbH")."""
    if not _LEGAL.search(text) or "," in text:
        return False
    named = False
    for word in re.split(r"\s+", text.strip()):
        w = word.strip(",;:")
        if not w or _LEGAL.fullmatch(w) or _LEGAL.search(" " + w + " "):
            continue
        if w.casefold() in _COMPANY_CONNECTOR:
            continue
        if w.endswith("-") and _name_token(w[:-1]):  # "Garten- und Landschaftsbau"
            continue
        if not (_name_token(w) or _role_word(w)):
            return False
        named = True
    return named


def _phone(text: str) -> bool:
    match = _PHONE.fullmatch(text)
    if not match:
        return False
    number = match["number"]
    digits = sum(ch.isdigit() for ch in number)
    if not 7 <= digits <= 15:
        return False
    extension = re.search(r"-\s?(\d{4})$", number)
    if extension and re.fullmatch(r"(?:[01]\d|2[0-3])[0-5]\d", extension[1]):
        return False  # "-1530" reads as a time
    return not _HIDDEN_DATE.search(number.replace("(0)", " "))


def _contact(text: str) -> bool:
    """A phone or fax number, an e-mail address or a web address whose words are in no
    vocabulary (and that holds no digit outside a phone number)."""
    if _phone(text):
        return True
    return bool((_EMAIL.fullmatch(text) or _URL.fullmatch(text)) and _clean(text))


def _town(text: str) -> bool:
    words = [w.strip("()") for w in text.split()]
    if not 1 <= len(words) <= 5 or "," in text:
        return False
    if words[0] in _TOWN_CONNECTORS or words[-1] in _TOWN_CONNECTORS:
        return False
    return all(w in _TOWN_CONNECTORS or _name_token(w) for w in words)


def _street(text: str) -> bool:
    """A street and house number: the word before the number ends in a street suffix."""
    match = _STREET_ADDRESS.fullmatch(text)
    if not match:
        return False
    words = match["street"].split()
    if not words or len(words) > 4:
        return False
    last = words[-1]
    folded = last.casefold()
    suffix = next((s for s in _STREET_SUFFIXES if folded.endswith(s)), None)
    if suffix is None:
        return False
    alone = folded.strip("-") == suffix.rstrip(".")
    if alone and len(words) == 1 and not (match["prep"] and folded in _STREET_ALONE):
        return False  # "Weg 3", "Im Hof 2", "Zum Platz 2"
    if match["to"] and int(match["to"]) <= int(match["house"]):
        return False  # a range runs upwards ("9-11"); "15-3" reads as a date
    return all(_name_token(w) for w in words)


def _address(text: str) -> bool:
    if _street(text):
        return True
    postcode = _POSTCODE.fullmatch(text)
    if postcode:
        return _town(postcode["town"])
    box = _POST_BOX.fullmatch(text)
    return bool(box) and not _HIDDEN_DATE.search(box["number"])


def _register(text: str) -> bool:
    match = _REGISTER.fullmatch(text)
    if not match or _HIDDEN_DATE.search(text):
        return False
    return all(_town(match[group]) for group in ("court", "court_only", "seat") if match[group])


def _signature_segment(segment: str) -> bool:
    segment = segment.strip()
    if not segment:
        return True
    return bool(
        _name_words(segment, roles=True)
        or _roles(segment)
        or _company(segment)
        or _contact(segment)
        or _address(segment)
        or _register(segment)
    )


def _signature_line(line: str) -> bool:
    """A signature line holds only names, roles, a company, contact and address shapes
    (each part between "|", "·", "•", ",", ";", a spaced dash or wide spaces), a listed footer or
    a "-- " line."""
    if _delimiter(line):
        return True
    line = line.strip()
    if _signature_segment(line):
        return True
    parts = re.split(r"\s*[|·•,;]\s*|\s+[-\u2013\u2014]\s+|\s{2,}|\t", line)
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
        if _delimiter(line):
            return "\n".join(lines[:i]), _signature_ok("", lines[i + 1 :])
        folded, index = _folded_with_index(line)
        match = _CLOSING.search(folded)
        if match:
            start = index[match.start("closing")] if match.start("closing") < len(index) else 0
            end = match.end("closing")
            after = line[index[end] :] if end < len(index) else ""
            body = "\n".join([*lines[:i], line[:start]])
            return body, _signature_ok(after, lines[i + 1 :])
    for i, line in enumerate(lines):  # no closing: a thanks line may end the answer
        rest = [later for later in lines[i + 1 :] if later.strip()]
        stripped = line.casefold().strip()
        if i > 0 and rest and _THANKS_LINE.fullmatch(stripped.rstrip("!. ")):
            return "\n".join(lines[: i + 1]), _signature_ok("", lines[i + 1 :])
    return text, True


def _after_closing(text: str) -> bool:
    """On the closing's own line: one to four name words, "aus" and a town or an office
    ("Grüße aus Musterstadt", "Grüße aus dem Büro"), or a second closing after "/"
    ("Beste Grüße / Best regards")."""
    text = text.strip(" \t,.:;!-")
    second = re.fullmatch(r"[/|]\s*(?:" + _CLOSINGS + r")\b(.*)", text, re.IGNORECASE)
    if second:
        text = second[1].strip(" \t,.:;!-")
    place = re.fullmatch(r"aus\s+(?:dem\s+|der\s+)?(.+)", text)
    return _name_words(text) or bool(
        place and (_town(place[1]) or all(_role_word(w) for w in place[1].split()))
    )


def _signature_ok(after_closing: str, block: list[str]) -> bool:
    """What follows a closing formula on its own line may only be a name; every line
    below it must be a signature line (see _signature_line)."""
    if not _after_closing(after_closing):
        return False
    lines = [line for line in block if line.strip()]
    if len(lines) + (1 if after_closing.strip() else 0) > MAX_SIGNATURE_LINES:
        return False
    return all(_signature_line(line) for line in lines)


def _without_greeting(body: str) -> str:
    """Takes away a greeting at the start and the names after it. The stretch up to the
    first comma, "!" or line break may hold only salutation words and name words;
    otherwise nothing is taken away and the greeting is read as part of the answer."""
    folded, index = _folded_with_index(body)
    match = _GREETING.match(folded)
    if not match:
        return body
    rest = body[index[match.end()] :] if match.end() < len(index) else ""
    end = re.search(r"[,\n!]", rest)
    if end:
        stretch = rest[: end.start()]
        words = stretch.split()
        if (
            len(words) <= 6
            and all(w.strip(".").casefold() in _SALUTATION_WORDS or _name_token(w) for w in words)
            and not (words and words[-1].strip(".").casefold() in _NEEDS_NAME)
        ):
            return rest[end.end() :]  # the greeting with the name after it
    return body  # the greeting word stays and is read with the rest: no plain agreement


def _characters_ok(text: str) -> bool:
    """Only Latin letters, ASCII digits, plain whitespace, ordinary punctuation and the
    listed positive emoji (rule 1). Listed footer lines are exact and not read here."""
    for line in text.split("\n"):
        if _footer(line):
            continue
        for ch in line:
            if ch in " \t\r" or "0" <= ch <= "9" or ch in _PUNCTUATION:
                continue
            if ch in _EMOJI or ch in _EMOJI_MODIFIERS:
                continue
            if ch.isalpha() and unicodedata.name(ch, "").startswith("LATIN"):
                continue
            return False
    return True


def _asks(body: str) -> bool:
    folded = body.casefold()
    if "?" in folded:
        return True
    return bool(_QUESTION.search(folded)) and not _STATEMENT_SO.search(folded)


def _words_agree(body: str) -> bool:
    """The body asserts agreement with allowed words only (rule 2)."""
    if _asks(body):
        return False
    body = _EMOTICON.sub(" ", body)
    body = "".join(" " if ch in _EMOJI or ch in _EMOJI_MODIFIERS else ch for ch in body)
    if any(not (ch.isalpha() or ch.isspace() or ch in _BODY_PUNCTUATION) for ch in body):
        return False  # a digit, or punctuation a plain agreement does not need
    if re.search(r"\bS[oO]\b", body):
        return False  # "So." (Sonntag) written with a capital; "so" in lower case is a word
    words = re.findall(r"[^\W\d_]+", _normalise(body))
    kept = []
    for i, word in enumerate(words):
        if word in ("wie", "as"):
            if i + 1 < len(words) and words[i + 1] in _PARTICIPLES:
                continue
            return False
        if word in _PARTICIPLES and i > 0 and words[i - 1] in ("wie", "as"):
            continue
        kept.append(word)
    if not kept or not all(word in _ALLOWED for word in kept):
        return False
    if any(word in _ASSERTIVE for word in kept):
        return True
    return any(word in _VERBAL for word in kept) and any(word in _SUBJECTS for word in kept)


def is_plain_agreement(text: str | None) -> bool:
    """Whether the Sender's text is an agreement and nothing else (see module docs)."""
    original = unicodedata.normalize("NFKC", text or "").replace("\r\n", "\n")
    if "?" in original or not _characters_ok(original):
        return False
    body, signature_ok = _split_signature(original)
    return signature_ok and _words_agree(_without_greeting(body.strip()))


def checked_intent(model_intent: str, text: str | None) -> str:
    """The model's intent, except that `confirm` must pass is_plain_agreement."""
    intent = model_intent if model_intent in INTENTS else "unclear"
    if intent != "confirm" or is_plain_agreement(text):
        return intent
    original = unicodedata.normalize("NFKC", text or "").replace("\r\n", "\n")
    body, signature_ok = _split_signature(original)
    considered = _normalise(body if signature_ok else original)
    if _asks(considered):
        return "unclear"
    if _CHANGE.search(considered) or _CHANGE_EXTRA.search(considered):
        return "change"
    return "unclear"
