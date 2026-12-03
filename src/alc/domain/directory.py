"""The Location directory (ADR-0005): minimised order rows, one entry per service point,
the adaptive prefix scan over order numbers, and ranking of search candidates.

Pure: no I/O. Contact fields of the order history (contact persons, Disposer e-mail
addresses, phone numbers and postal addresses) never get past `minimise_row`: the
mapping below is an allowlist, so any field not named here is dropped.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime
from difflib import SequenceMatcher

# --- order rows -----------------------------------------------------------------

# Order-history field -> OrderRow attribute. Everything else is dropped at the boundary.
ALLOWED_FIELDS: dict[str, str] = {
    "AUFTRAG_NR": "order_number",
    "AUFTRAG_POS_NR": "position_number",
    "AUFTRAG_DATUM": "order_date",
    "WUNSCH_DATUM": "requested_date",
    "AUSFUEHRUNG_DATUM": "performed_date",
    "AUFTRAGSART": "action",
    "AUFTRAGSTYP": "order_type",
    "AUFTRAGSSTATUS": "order_status",
    "ANFAHRRYTHMUS": "rhythm",
    "PLAN_MENGE": "planned_quantity",
    "ECHT_MENGE": "actual_quantity",
    "KUNDE_NR": "customer_number",
    "CUSTOMER_NAME": "customer_name",
    "CUSTOMER_NAME_2": "customer_name_2",
    "LOCATION_ID": "location_id",
    "STANDORT_NR": "location_number",
    "STANDORT_NAME": "location_name",
    "STANDORT_NAME_EXTERN": "location_name_external",
    "STANDORT_STRASSE": "location_street",
    "STANDORT_POSTLEITZAHL": "location_postcode",
    "STANDORT_ORT": "location_city",
    "STANDORT_LAND": "location_country",
    "LEISTUNGSORT_NR": "service_point",
    "BEHAELTER": "container",
    "BEHAELTER_NR": "container_number",
    "SORTE": "waste_type",
    "SORTE_NR": "waste_type_number",
    "AVV_NR": "avv_code",
    "AVV_BESCHREIBUNG": "avv_description",
    "ENTSORGER_NR_BEAUFTRAGTER": "commissioned_disposer_number",
    "ENTSORGER_NAME_B": "commissioned_disposer_name",
    "ENTSORGER_NR_LEISTENDER": "performing_disposer_number",
    "ENTSORGER_NAME_L": "performing_disposer_name",
    "KOSTENTRAEGER_NR": "cost_bearer_number",
    "REFERENZ_NR_EXTERN": "external_reference",
    "EXTERNE_STANDORT_NR": "external_location_number",
}
_DATE_FIELDS = {"order_date", "requested_date", "performed_date"}
_INT_FIELDS = {"planned_quantity", "actual_quantity"}
MAX_TEXT = 300

# Order history writes order numbers as "En" + 8 digits; Senders and models write "EN".
# Both are matched against the whole string (`fullmatch`): with `match`, a `$` would
# also accept a trailing newline. Digits are ASCII only: `\d` (and str.isdigit) would also
# take Arabic-Indic or fullwidth digits, which no order number has.
ORDER_NUMBER = re.compile(r"EN[0-9]{8}", re.IGNORECASE | re.ASCII)
PATTERN = re.compile(r"EN[0-9]{0,8}%?", re.ASCII)


def is_order_number(value: object) -> bool:
    return isinstance(value, str) and ORDER_NUMBER.fullmatch(value) is not None


def is_pattern(value: object) -> bool:
    return isinstance(value, str) and PATTERN.fullmatch(value) is not None


ROW_CAP = 400  # the order-history service returns at most this many rows per call
FULL_PATTERN_LENGTH = 10  # "EN" + 8 digits


@dataclass(frozen=True, slots=True)
class OrderRow:
    """One order position, minimised (no contact data)."""

    order_number: str | None = None
    position_number: str | None = None
    order_date: date | None = None
    requested_date: date | None = None
    performed_date: date | None = None
    action: str | None = None
    order_type: str | None = None
    order_status: str | None = None
    rhythm: str | None = None
    planned_quantity: int | None = None
    actual_quantity: int | None = None
    customer_number: str | None = None
    customer_name: str | None = None
    customer_name_2: str | None = None
    location_id: str | None = None
    location_number: str | None = None
    location_name: str | None = None
    location_name_external: str | None = None
    location_street: str | None = None
    location_postcode: str | None = None
    location_city: str | None = None
    location_country: str | None = None
    service_point: str | None = None
    container: str | None = None
    container_number: str | None = None
    waste_type: str | None = None
    waste_type_number: str | None = None
    avv_code: str | None = None
    avv_description: str | None = None
    commissioned_disposer_number: str | None = None
    commissioned_disposer_name: str | None = None
    performing_disposer_number: str | None = None
    performing_disposer_name: str | None = None
    cost_bearer_number: str | None = None
    external_reference: str | None = None
    external_location_number: str | None = None


def _as_date(value) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _as_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _as_text(value) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        value = str(value)
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:MAX_TEXT] or None


def minimise_row(raw: dict) -> OrderRow:
    """Keep only the allowlisted fields of one order-history row, typed."""
    values = {}
    for source, target in ALLOWED_FIELDS.items():
        value = raw.get(source)
        if target in _DATE_FIELDS:
            values[target] = _as_date(value)
        elif target in _INT_FIELDS:
            values[target] = _as_int(value)
        else:
            values[target] = _as_text(value)
    return OrderRow(**values)


# --- directory entries ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DirectoryEntry:
    """One service point at a Location, with its most recent order."""

    service_point: str
    customer_number: str | None = None
    customer_name: str | None = None
    customer_name_2: str | None = None
    location_id: str | None = None
    location_number: str | None = None
    location_name: str | None = None
    location_street: str | None = None
    location_postcode: str | None = None
    location_city: str | None = None
    location_country: str | None = None
    container: str | None = None
    container_number: str | None = None
    waste_type: str | None = None
    waste_type_number: str | None = None
    avv_code: str | None = None
    avv_description: str | None = None
    order_type: str | None = None
    rhythm: str | None = None
    commissioned_disposer_number: str | None = None
    commissioned_disposer_name: str | None = None
    performing_disposer_number: str | None = None
    performing_disposer_name: str | None = None
    last_order_number: str | None = None
    last_order_action: str | None = None
    last_order_date: date | None = None
    last_planned_quantity: int | None = None
    last_seen_at: datetime | None = None

    @property
    def location_key(self) -> tuple[str, str]:
        return (self.customer_number or "", self.location_id or "")

    def to_dict(self) -> dict:
        out = {f.name: getattr(self, f.name) for f in fields(self)}
        for key in ("last_order_date", "last_seen_at"):
            if out[key] is not None:
                out[key] = out[key].isoformat()
        return out

    @classmethod
    def from_dict(cls, data: dict) -> DirectoryEntry:
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        if isinstance(values.get("last_order_date"), str):
            values["last_order_date"] = date.fromisoformat(values["last_order_date"])
        if isinstance(values.get("last_seen_at"), str):
            values["last_seen_at"] = datetime.fromisoformat(values["last_seen_at"])
        return cls(**values)


def _newness(row: OrderRow) -> tuple:
    return (row.order_date or date.min, row.order_number or "", row.position_number or "")


def entry_from_row(row: OrderRow) -> DirectoryEntry:
    assert row.service_point
    return DirectoryEntry(
        service_point=row.service_point,
        customer_number=row.customer_number,
        customer_name=row.customer_name,
        customer_name_2=row.customer_name_2,
        location_id=row.location_id,
        location_number=row.location_number,
        location_name=row.location_name or row.location_name_external,
        location_street=row.location_street,
        location_postcode=row.location_postcode,
        location_city=row.location_city,
        location_country=row.location_country,
        container=row.container,
        container_number=row.container_number,
        waste_type=row.waste_type,
        waste_type_number=row.waste_type_number,
        avv_code=row.avv_code,
        avv_description=row.avv_description,
        order_type=row.order_type,
        rhythm=row.rhythm,
        commissioned_disposer_number=row.commissioned_disposer_number,
        commissioned_disposer_name=row.commissioned_disposer_name,
        performing_disposer_number=row.performing_disposer_number,
        performing_disposer_name=row.performing_disposer_name,
        last_order_number=row.order_number,
        last_order_action=row.action,
        last_order_date=row.order_date,
        last_planned_quantity=row.planned_quantity,
    )


def entries_from_rows(rows: Iterable[OrderRow]) -> list[DirectoryEntry]:
    """One entry per service point, from its newest order position among `rows`.

    Rows without a service point, Customer number or Location id are skipped: without
    them an entry cannot be told apart from other unidentified ones, and all of those
    would collapse into one search candidate.
    """
    newest: dict[str, OrderRow] = {}
    for row in rows:
        if not (row.service_point and row.customer_number and row.location_id):
            continue
        current = newest.get(row.service_point)
        if current is None or _newness(row) > _newness(current):
            newest[row.service_point] = row
    return [entry_from_row(r) for r in newest.values()]


# --- adaptive prefix scan ---------------------------------------------------------


@dataclass
class ScanCursor:
    """Where the directory refresh stands: a stack of prefixes still to call.

    The last element is called next. A call that returns the row cap pushes the ten
    one-digit-longer prefixes, the highest (newest order numbers) on top. A prefix whose
    call fails in MAX_FAILED_RUNS runs in a row is split one digit deeper (or, at full
    length, skipped for this cycle) so it cannot hold up the rest of the scan.
    """

    pending: list[str] = field(default_factory=list)
    cycle: int = 0  # completed full scans
    calls_in_cycle: int = 0
    failed_prefix: str | None = None  # the prefix whose call failed in the last run(s)
    failed_runs: int = 0  # consecutive runs in which that prefix failed
    skipped: list[str] = field(default_factory=list)  # full order numbers given up this cycle

    def next_prefix(self) -> str | None:
        return self.pending[-1] if self.pending else None

    def to_json(self) -> str:
        return json.dumps(
            {
                "pending": self.pending,
                "cycle": self.cycle,
                "calls_in_cycle": self.calls_in_cycle,
                "failed_prefix": self.failed_prefix,
                "failed_runs": self.failed_runs,
                "skipped": self.skipped,
            }
        )

    @classmethod
    def from_json(cls, text: str | None) -> ScanCursor:
        if not text:
            return cls()
        data = json.loads(text)
        pending = [p for p in data.get("pending", []) if is_pattern(p)]
        failed = data.get("failed_prefix")
        return cls(
            pending=pending,
            cycle=int(data.get("cycle", 0)),
            calls_in_cycle=int(data.get("calls_in_cycle", 0)),
            failed_prefix=failed if is_pattern(failed) else None,
            failed_runs=int(data.get("failed_runs", 0)) if is_pattern(failed) else 0,
            skipped=[p for p in data.get("skipped", []) if is_pattern(p)],
        )


def seed_cursor(year: int, cycle: int = 0) -> ScanCursor:
    """Current and previous year's order numbers; the current year is scanned first."""
    current, previous = f"EN{year % 100:02d}", f"EN{(year - 1) % 100:02d}"
    return ScanCursor(pending=[previous, current], cycle=cycle)


def pattern_for(prefix: str) -> str:
    return prefix if len(prefix) >= FULL_PATTERN_LENGTH else f"{prefix}%"


def next_cursor_after_call(
    cursor: ScanCursor, prefix: str, rows_returned: int, cap: int = ROW_CAP
) -> ScanCursor:
    pending = [p for p in cursor.pending if p != prefix]
    if rows_returned >= cap and len(prefix) < FULL_PATTERN_LENGTH:
        pending.extend(f"{prefix}{d}" for d in range(10))  # "…9" ends on top
    failed = (
        (None, 0)
        if prefix == cursor.failed_prefix
        else (
            cursor.failed_prefix,
            cursor.failed_runs,
        )
    )
    return replace(
        cursor,
        pending=pending,
        calls_in_cycle=cursor.calls_in_cycle + 1,
        failed_prefix=failed[0],
        failed_runs=failed[1],
    )


MAX_FAILED_RUNS = 3


def next_cursor_after_failure(
    cursor: ScanCursor, prefix: str, max_failed_runs: int = MAX_FAILED_RUNS
) -> tuple[ScanCursor, str | None]:
    """Count a run that failed on `prefix`. After `max_failed_runs` such runs in a row the
    prefix is split into its ten one-digit-longer prefixes ("split") or, when it is a
    full order number, dropped for this cycle ("skipped"); otherwise nothing changes
    but the count (None). Only for a failure of this prefix: an outage of the whole
    service leaves the cursor as it is (alc.directory_refresh)."""
    runs = cursor.failed_runs + 1 if cursor.failed_prefix == prefix else 1
    if runs < max_failed_runs:
        return replace(cursor, failed_prefix=prefix, failed_runs=runs), None
    pending = [p for p in cursor.pending if p != prefix]
    if len(prefix) < FULL_PATTERN_LENGTH:
        pending.extend(f"{prefix}{d}" for d in range(10))
        return replace(cursor, pending=pending, failed_prefix=None, failed_runs=0), "split"
    skipped = [*cursor.skipped, prefix]
    return (
        replace(cursor, pending=pending, failed_prefix=None, failed_runs=0, skipped=skipped),
        "skipped",
    )


# --- search candidates ---------------------------------------------------------------

MAX_CANDIDATES = 8
WEIGHTS = {"company": 0.5, "street": 0.25, "postcode": 0.15, "city": 0.1}
# A field agrees at or above this similarity; a given field below CONTRADICTS says the
# candidate is a different place (a postcode agrees only when equal).
AGREES = {"company": 0.8, "street": 0.8, "postcode": 1.0, "city": 0.8}
CONTRADICTS = {"company": 0.6, "street": 0.5, "postcode": 1.0, "city": 0.5}
# Weaker candidates still go to the tie-break; below this they are not shown at all.
MIN_CANDIDATE_SCORE = 0.35

# Words that say what kind of business or legal form a company is, not which one it is.
# A company name is compared on its other words only, so "Recycling" or "Bau GmbH"
# agrees with nothing. Compared after folding umlauts (ä -> ae, ß -> ss).
GENERIC_COMPANY_WORDS = frozenset(
    """
    gmbh mbh ag kg ohg ug gbr ek e k co kgaa se ltd inc haftungsbeschraenkt eg ev
    gesellschaft und der die das fuer von am an im in zu
    recycling entsorgung entsorgungs entsorger bau bauunternehmen bauunternehmung
    baugesellschaft service services dienst dienste dienstleistung dienstleistungen
    handel handels logistik transport transporte spedition holding gruppe group
    international deutschland betrieb betriebe industrie technik systeme umwelt
    umweltservice containerdienst container abfall abfallwirtschaft rohstoffe
    stadt gemeinde baustelle lager filiale niederlassung standort zentrale hauptsitz
    """.split()
)
_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_NON_WORD = re.compile(r"[^0-9a-z]+")


def _distinctive_words(name: str) -> list[str]:
    words = _NON_WORD.sub(" ", name.casefold().translate(_FOLD)).split()
    return [w for w in words if w not in GENERIC_COMPANY_WORDS and len(w) > 1]


def _same_word(a: str, b: str) -> bool:
    """Equal, a typo apart ("schmitt"/"schmidt"), or one is the other plus a generic word
    ("muellerbau"/"mueller")."""
    if a == b:
        return True
    if min(len(a), len(b)) >= 5 and SequenceMatcher(None, a, b).ratio() >= 0.85:
        return True
    short, long_ = sorted((a, b), key=len)
    return (
        len(short) >= 4
        and long_.startswith(short)
        and long_[len(short) :] in (GENERIC_COMPANY_WORDS)
    )


def _coverage(words: list[str], others: list[str]) -> float:
    if not words:
        return 0.0
    return sum(any(_same_word(w, o) for o in others) for w in words) / len(words)


def company_agreement(query: str | None, *names: str | None) -> float | None:
    """How well a company name from a mail agrees with the best of `names`, on their
    distinctive words: 1.0 when each side's words are all found in the other, lower
    when either has words the other lacks ("Schmidt" against "Autohaus Schmidt": 0.5),
    0.0 when the query has no distinctive word at all ("Recycling"). None when there
    is no query."""
    if not query or not query.strip():
        return None
    wanted = _distinctive_words(query)
    if not wanted:
        return 0.0
    best = 0.0
    for name in names:
        have = _distinctive_words(name or "")
        if have:
            best = max(best, min(_coverage(wanted, have), _coverage(have, wanted)))
    return best


def _stem(word: str) -> str:
    """A word without a generic trailing part ("muellerbau" -> "mueller")."""
    for generic in sorted(GENERIC_COMPANY_WORDS, key=len, reverse=True):
        if len(generic) > 2 and word.endswith(generic) and len(word) - len(generic) >= 4:
            return word[: -len(generic)]
    return word


def _company_tokens(name: str | None) -> set[str]:
    return {_stem(w) for w in _distinctive_words(name or "")}


def company_exact(query: str | None, *names: str | None) -> bool:
    """Whether every distinctive word of the mail's company is exactly one of a name's
    distinctive words, after normalisation (case, umlaut and ß folding, legal-form and
    generic words removed, a generic tail cut off). No similarity: "Müller" never
    matches "Möller", "Mueller" always matches "Müller". False without a distinctive
    word in the query."""
    wanted = _company_tokens(query)
    if not wanted:
        return False
    return any(wanted <= _company_tokens(name) for name in names if name)


_HOUSE_NUMBER = re.compile(r"\b(\d{1,4})\s*([a-z])?(?:\s*[-/]\s*\d{1,4}\s*[a-z]?)?\s*$")


def house_number(street: str | None) -> str | None:
    """The house number at the end of a street ("Musterweg 12 a" -> "12a"), if any."""
    match = _HOUSE_NUMBER.search((street or "").casefold().strip().rstrip("."))
    return f"{match[1]}{match[2] or ''}" if match else None


def house_numbers_agree(given: str | None, known: str | None) -> bool:
    """False only when both streets carry a house number and they differ."""
    a, b = house_number(given), house_number(known)
    return a is None or b is None or a == b


@dataclass(frozen=True, slots=True)
class ScoredEntry:
    """A directory entry with its similarity per search field (None: field not given).

    `company` is the distinctive-word agreement (company_agreement), the others are
    trigram similarities (street, city) or equality (postcode)."""

    entry: DirectoryEntry
    company: float | None = None
    street: float | None = None
    postcode: float | None = None
    city: float | None = None
    # The mail's company matches the Customer exactly (company_exact), not just similarly.
    company_exact: bool = False
    # False when the mail's street and the entry's carry different house numbers.
    house_number_agrees: bool = True

    @property
    def score(self) -> float:
        given = {k: getattr(self, k) for k in WEIGHTS if getattr(self, k) is not None}
        if not given:
            return 0.0
        total = sum(WEIGHTS[k] for k in given)
        return sum(WEIGHTS[k] * v for k, v in given.items()) / total

    def _agrees(self, name: str) -> bool:
        value = getattr(self, name)
        return value is not None and value >= AGREES[name]

    @property
    def contradicted(self) -> bool:
        """A field the mail gives that does not fit this entry. A company that matches
        exactly does not contradict, even when the Customer's name has more words
        ("Müller" for "Müller & Söhne Bau GmbH")."""
        return any(
            getattr(self, k) is not None
            and getattr(self, k) < CONTRADICTS[k]
            and not (k == "company" and self.company_exact)
            for k in WEIGHTS
        )

    @property
    def strong(self) -> bool:
        """Decisive on its own: the company matches exactly (company_exact) and the
        postcode or the street (with the same house number, when both have one) agrees,
        and no given field contradicts. A company that is only similar, or no company at
        all, is never decisive: the tie-break or the Sender decides."""
        if self.contradicted or not self.company_exact:
            return False
        street = self._agrees("street") and self.house_number_agrees
        return street or self._agrees("postcode")


@dataclass(frozen=True, slots=True)
class Candidate:
    """One Customer and Location that a mail may refer to, with its service points."""

    customer_number: str | None
    customer_name: str | None
    customer_name_2: str | None
    location_id: str | None
    location_number: str | None
    location_name: str | None
    location_street: str | None
    location_postcode: str | None
    location_city: str | None
    score: float
    strong: bool
    service_points: tuple[DirectoryEntry, ...]

    @classmethod
    def from_entries(
        cls, entries: Sequence[DirectoryEntry], score: float = 1.0, strong: bool = True
    ) -> Candidate:
        first = max(entries, key=lambda e: e.last_order_date or date.min)
        return cls(
            customer_number=first.customer_number,
            customer_name=first.customer_name,
            customer_name_2=first.customer_name_2,
            location_id=first.location_id,
            location_number=first.location_number,
            location_name=first.location_name,
            location_street=first.location_street,
            location_postcode=first.location_postcode,
            location_city=first.location_city,
            score=score,
            strong=strong,
            service_points=tuple(sorted(entries, key=lambda e: e.service_point)),
        )

    @property
    def address(self) -> str:
        town = " ".join(p for p in (self.location_postcode, self.location_city) if p)
        return ", ".join(p for p in (self.location_street, town) if p)


_STREET_WORD = re.compile(r"(strasse|str\.?)(?=\s|$)")


def _street_name(street: str) -> str:
    """A street without its house number, folded ("Hauptstr. 5" -> "hauptstrasse")."""
    name = street.casefold().translate(_FOLD).strip().rstrip(".")
    match = _HOUSE_NUMBER.search(name)
    if match:
        name = name[: match.start()]
    name = _NON_WORD.sub("", _STREET_WORD.sub("strasse", name.strip()))
    # Compared on what names the street, not on its kind ("Bahnhofstraße" and
    # "Hafenstraße" share "strasse" but are different streets).
    core = _STREET_KIND.sub("", name)
    return core if len(core) >= 3 else name


_STREET_KIND = re.compile(r"(strasse|weg|platz|allee|ring|gasse|damm|ufer|chaussee)$")


def _place_differs(given: str | None, known: str | None, field: str) -> bool:
    """Whether a street (or city) named in a mail is another one than the directory's:
    a street must agree (AGREES), a city must not contradict (CONTRADICTS) and may be
    the short form of the other ("Frankfurt" for "Frankfurt am Main")."""
    if not given or not given.strip() or not known or not known.strip():
        return False
    if field == "street":
        a, b = _street_name(given), _street_name(known)
    else:
        a, b = (_NON_WORD.sub("", v.casefold().translate(_FOLD)) for v in (given, known))
    if not a or not b:
        return False
    if field == "city" and (a.startswith(b) or b.startswith(a)):
        return False
    ratio = SequenceMatcher(None, a, b).ratio()
    return ratio < (AGREES if field == "street" else CONTRADICTS)[field]


def cited_contradicted(
    cited: Candidate,
    *,
    company: str | None = None,
    street: str | None = None,
    postcode: str | None = None,
    city: str | None = None,
) -> bool:
    """Whether what the mail says about Customer and Location contradicts the one of an
    order it cites (review 4). A company given must match exactly (company_exact; a
    merely similar name is a contradiction), a postcode given must be the Location's,
    a street given must name the same street with the same house number, a city must
    not be another one. Fields the mail or the directory lacks contradict nothing."""
    if company and company.strip():
        names = (cited.customer_name, cited.customer_name_2, cited.location_name)
        if not company_exact(company, *names):
            return True
    if postcode and postcode.strip() and cited.location_postcode:
        if postcode.strip() != cited.location_postcode.strip():
            return True
    if street and cited.location_street:
        if not house_numbers_agree(street, cited.location_street):
            return True
        if _place_differs(street, cited.location_street, "street"):
            return True
    return _place_differs(city, cited.location_city, "city")


def group_by_location(entries: Iterable[DirectoryEntry]) -> list[Candidate]:
    groups: dict[tuple[str, str], list[DirectoryEntry]] = {}
    for e in entries:
        groups.setdefault(e.location_key, []).append(e)
    return [Candidate.from_entries(g) for g in groups.values()]


def score_found(
    entry: DirectoryEntry,
    *,
    company: str | None,
    street: str | None,
    free: str | None,
    s_street: float | None,
    s_postcode: float | None,
    s_city: float | None,
) -> ScoredEntry:
    """One entry the search found, scored for Customer Resolution. The search (SQL in
    alc.db.directory, or a Feedback Case's snapshot in alc.benchmark.harness) finds the
    rows and gives the street, postcode and city similarities; the company field is
    scored here on its distinctive words (company_agreement, the better of the company
    against the Customer's names and the Location name and of the site name against the
    Location and Customer name), with the strict flags (company_exact, house numbers)."""
    scores = [
        s
        for s in (
            company_agreement(
                company, entry.customer_name, entry.customer_name_2, entry.location_name
            ),
            company_agreement(free, entry.location_name, entry.customer_name),
        )
        if s is not None
    ]
    return ScoredEntry(
        entry=entry,
        company=max(scores) if scores else None,
        street=s_street,
        postcode=s_postcode,
        city=s_city,
        company_exact=company_exact(
            company, entry.customer_name, entry.customer_name_2, entry.location_name
        ),
        house_number_agrees=house_numbers_agree(street, entry.location_street),
    )


def rank_candidates(scored: Iterable[ScoredEntry]) -> list[Candidate]:
    """Group scored entries by Customer and Location, best first, at most eight."""
    groups: dict[tuple[str, str], list[ScoredEntry]] = {}
    for s in scored:
        groups.setdefault(s.entry.location_key, []).append(s)
    candidates = [
        Candidate.from_entries(
            [s.entry for s in group],
            score=round(max(s.score for s in group), 4),
            strong=any(s.strong for s in group),
        )
        for group in groups.values()
    ]
    candidates.sort(key=lambda c: (-c.score, c.customer_number or "", c.location_id or ""))
    return candidates[:MAX_CANDIDATES]


@dataclass(frozen=True)
class ResolutionDecision:
    resolved: Candidate | None
    needs_tie_break: tuple[Candidate, ...] = ()


def decide_resolution(candidates: Sequence[Candidate]) -> ResolutionDecision:
    """The deterministic rule of Customer Resolution (ADR-0003).

    Exactly one strong candidate resolves: the company matches it exactly and the
    postcode or street agrees (ScoredEntry.strong), and none contradicts; two such
    candidates resolve nothing. A single field, however well it matches, never
    resolves. Otherwise the plausible candidates go to the tie-break,
    which may only choose one of them, or the Sender is asked.
    """
    above = [c for c in candidates if c.strong]
    if len(above) == 1:
        return ResolutionDecision(resolved=above[0])
    plausible = tuple(c for c in candidates if c.score >= MIN_CANDIDATE_SCORE)
    return ResolutionDecision(resolved=None, needs_tie_break=plausible)
