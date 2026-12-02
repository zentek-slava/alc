"""The Location directory in PostgreSQL: schema, upsert, trigram search, purge, cursor."""

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import text

from alc.db.directory import SqlLocationDirectory
from alc.domain.directory import ScanCursor, entries_from_rows, minimise_row
from tests.test_directory_domain import CONTACT_FIELDS, raw_row

SEEN = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)


def entries(**overrides):
    return entries_from_rows([minimise_row(raw_row(**overrides))])


async def test_directory_has_no_contact_columns_and_trigram_indexes(sessions):
    async with sessions() as s:
        columns = set(
            await s.scalars(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'directory_entry'"
                )
            )
        )
        indexes = set(
            await s.scalars(
                text("SELECT indexdef FROM pg_indexes WHERE tablename = 'directory_entry'")
            )
        )
        extension = await s.scalar(
            text("SELECT extname FROM pg_extension WHERE extname = 'pg_trgm'")
        )
    forbidden = {"contact", "email", "phone", "telefon", "ansprechpartner", "entsorger_strasse"}
    assert not [c for c in columns if any(f in c for f in forbidden)]
    for field in CONTACT_FIELDS:
        assert field.lower() not in columns
    assert extension == "pg_trgm"
    assert sum("gin_trgm_ops" in i for i in indexes) == 5


async def test_upsert_keeps_the_newest_order_and_always_refreshes_last_seen(sessions):
    directory = SqlLocationDirectory(sessions)
    await directory.upsert(
        entries(AUFTRAG_NR="EN26000009", AUFTRAG_DATUM="2026-11-20 00:00:00.000"), SEEN
    )
    later = SEEN + timedelta(hours=6)
    await directory.upsert(
        entries(
            AUFTRAG_NR="EN26000001", AUFTRAG_DATUM="2026-10-01 00:00:00.000", AUFTRAGSART="holen"
        ),
        later,
    )
    (entry,) = await directory.location_entries("1000001", "501")
    assert entry.last_order_number == "EN26000009"
    assert entry.last_order_action == "tauschen"
    assert entry.last_order_date == date(2026, 11, 20)
    assert entry.last_seen_at == later

    await directory.upsert(
        entries(
            AUFTRAG_NR="EN26000020", AUFTRAG_DATUM="2026-12-01 00:00:00.000", AUFTRAGSART="leeren"
        ),
        later,
    )
    (entry,) = await directory.location_entries("1000001", "501")
    assert (entry.last_order_number, entry.last_order_action) == ("EN26000020", "leeren")


async def test_search_ranks_by_company_and_address_and_groups_service_points(sessions):
    directory = SqlLocationDirectory(sessions)
    rows = [
        raw_row(LEISTUNGSORT_NR="900001"),
        raw_row(LEISTUNGSORT_NR="900002", SORTE="Holz"),
        raw_row(
            LEISTUNGSORT_NR="900010",
            KUNDE_NR="1000002",
            LOCATION_ID=777,
            CUSTOMER_NAME="Muster Recycling AG",
            STANDORT_NAME="Werk Süd",
            STANDORT_STRASSE="Industriestraße 9",
            STANDORT_POSTLEITZAHL="99999",
            STANDORT_ORT="Andernorts",
        ),
    ]
    await directory.upsert(entries_from_rows([minimise_row(r) for r in rows]), SEEN)

    candidates = await directory.search(
        company="Beispiel Bau", street="Musterweg 1", postcode="12345", city="Musterstadt"
    )
    assert candidates[0].customer_number == "1000001"
    assert [e.service_point for e in candidates[0].service_points] == ["900001", "900002"]
    assert candidates[0].score >= 0.8
    assert all(c.customer_number != "1000002" or c.score < 0.5 for c in candidates)

    only_postcode = await directory.search(postcode="99999")
    assert [c.customer_number for c in only_postcode] == ["1000002"]
    assert await directory.search(company="Gänzlich Unbekannt Handels KG") == []
    assert await directory.search() == []


def place(sp, customer, location, name, street, postcode, city, **kw):
    return raw_row(
        LEISTUNGSORT_NR=sp,
        KUNDE_NR=customer,
        LOCATION_ID=location,
        CUSTOMER_NAME=name,
        STANDORT_NAME=kw.pop("site", "Hof"),
        STANDORT_STRASSE=street,
        STANDORT_POSTLEITZAHL=postcode,
        STANDORT_ORT=city,
        **kw,
    )


async def _resolve(directory, **query):
    from alc.domain.directory import decide_resolution

    candidates = await directory.search(**query)
    return candidates, decide_resolution(candidates)


async def test_resolution_needs_two_agreeing_fields_and_a_distinctive_name(sessions):
    """S3, on real pg_trgm: one matching field never resolves deterministically."""
    async with sessions.begin() as s:
        await s.execute(text("DELETE FROM directory_entry"))
    directory = SqlLocationDirectory(sessions)
    rows = [
        place(
            "910001", "2000001", 801, "Autohaus Schmidt GmbH", "Ringstraße 4", "20001", "Nordstadt"
        ),
        place("910002", "2000002", 802, "Muster Recycling AG", "Hafenweg 7", "20002", "Südstadt"),
        place(
            "910003", "2000003", 803, "Weber Logistik KG", "Lindenallee 12", "20003", "Weststadt"
        ),
        place("910004", "2000004", 804, "Müller Bau GmbH", "Kirchplatz 1", "20004", "Oststadt"),
        place("910005", "2000005", 805, "Müller Bau GmbH", "Bahnhofstraße 30", "20005", "Oststadt"),
    ]
    await directory.upsert(entries_from_rows([minimise_row(r) for r in rows]), SEEN)

    # company only, and only part of a longer name: never resolves, not even after
    # the tie-break rule would accept it as plausible
    candidates, decision = await _resolve(directory, company="Schmidt GmbH")
    assert decision.resolved is None
    assert all(c.score < 0.8 for c in candidates)

    # company only, even when the name is exactly right: the tie-break decides
    candidates, decision = await _resolve(directory, company="Weber Logistik KG")
    assert decision.resolved is None
    assert [c.customer_number for c in decision.needs_tie_break] == ["2000003"]

    # a generic word: no plausible candidate at all
    _, decision = await _resolve(directory, company="Recycling")
    assert decision.resolved is None and decision.needs_tie_break == ()

    # a street alone: whoever is there is only a candidate
    _, decision = await _resolve(directory, street="Lindenallee 12")
    assert decision.resolved is None

    # an exact company and the postcode or street resolve
    _, decision = await _resolve(directory, company="Weber Logistik", postcode="20003")
    assert decision.resolved is not None and decision.resolved.customer_number == "2000003"
    _, decision = await _resolve(directory, company="Weber", street="Lindenallee 12")
    assert decision.resolved is not None and decision.resolved.customer_number == "2000003"

    # a town is not an address; street and postcode without a company never resolve
    _, decision = await _resolve(directory, company="Weber Logistik", city="Weststadt")
    assert decision.resolved is None
    _, decision = await _resolve(directory, street="Lindenallee 12", postcode="20003")
    assert decision.resolved is None
    assert [c.customer_number for c in decision.needs_tie_break] == ["2000003"]

    # near-duplicate names: the city fits both, so the tie-break decides ...
    _, decision = await _resolve(directory, company="Müller Bau GmbH", city="Oststadt")
    assert decision.resolved is None
    assert {c.customer_number for c in decision.needs_tie_break} == {"2000004", "2000005"}
    # ... and the postcode tells them apart
    _, decision = await _resolve(directory, company="Mueller Bau", postcode="20005")
    assert decision.resolved is not None and decision.resolved.customer_number == "2000005"


async def test_search_parameters_are_bound_not_interpolated(sessions):
    directory = SqlLocationDirectory(sessions)
    await directory.upsert(entries(), SEEN)
    assert await directory.search(company="x'; DROP TABLE directory_entry; --") == []
    assert len(await directory.location_entries("1000001", "501")) == 1


async def test_purge_deletes_entries_not_seen_for_thirteen_months(sessions):
    directory = SqlLocationDirectory(sessions)
    await directory.upsert(
        entries(LEISTUNGSORT_NR="900001"), datetime.now(UTC) - timedelta(days=400)
    )
    await directory.upsert(entries(LEISTUNGSORT_NR="900002"), datetime.now(UTC))
    assert await directory.purge_unseen(timedelta(days=395)) == 1
    assert [e.service_point for e in await directory.location_entries("1000001", "501")] == [
        "900002"
    ]


async def test_cursor_and_stats_round_trip(sessions):
    directory = SqlLocationDirectory(sessions)
    assert (await directory.load_cursor()).pending == []
    cursor = ScanCursor(pending=["EN25", "EN261"], cycle=2, calls_in_cycle=5)
    await directory.save_cursor(cursor, run_at=SEEN)
    await directory.save_cursor(cursor, success_at=SEEN)
    assert await directory.load_cursor() == cursor
    await directory.upsert(entries(), SEEN)
    stats = await directory.stats()
    assert stats.entries == 1 and stats.last_success_at == SEEN


async def test_a_location_with_many_service_points_does_not_hide_a_second_one(sessions):
    """Rows are grouped into Locations before the search's limit, so one Location with
    more service points than the limit cannot crowd out another matching Location."""
    async with sessions.begin() as s:
        await s.execute(text("DELETE FROM directory_entry"))
    directory = SqlLocationDirectory(sessions)
    rows = [
        place(f"93{i:04d}", "3000001", 931, "Kranich Bau GmbH", "Feldweg 2", "30001", "Hochdorf")
        for i in range(250)
    ]
    rows.append(
        place("939999", "3000002", 932, "Kranich Bau GmbH", "Seeweg 8", "30002", "Tiefdorf")
    )
    await directory.upsert(entries_from_rows([minimise_row(r) for r in rows]), SEEN)

    candidates = await directory.search(company="Kranich Bau", street="Feldweg 2")
    assert {c.customer_number for c in candidates} == {"3000001", "3000002"}
    first = next(c for c in candidates if c.customer_number == "3000001")
    assert len(first.service_points) == 250


async def test_near_miss_names_house_numbers_and_twin_locations(sessions):
    """Review finding 3, on real pg_trgm: only an exact distinctive name plus an agreeing
    postcode or street (same house number) resolves, and only when one candidate does."""
    async with sessions.begin() as s:
        await s.execute(text("DELETE FROM directory_entry"))
    directory = SqlLocationDirectory(sessions)
    rows = [
        place("920001", "3000001", 901, "Möller Bau GmbH", "Hafenstraße 2", "30001", "Hafenstadt"),
        place(
            "920002", "3000002", 902, "Müller & Söhne Bau GmbH", "Deichweg 5", "30001", "Hafenstadt"
        ),
        place("920003", "3000003", 903, "Moeller Transporte KG", "Kaiweg 9", "30001", "Hafenstadt"),
        # one Customer, the same name at two Locations in one postcode
        place("920004", "3000004", 904, "Zander Beispiel GmbH", "Ringweg 3", "30002", "Feldstadt"),
        place("920005", "3000004", 905, "Zander Beispiel GmbH", "Ringweg 7", "30002", "Feldstadt"),
    ]
    await directory.upsert(entries_from_rows([minimise_row(r) for r in rows]), SEEN)

    # "Müller" + postcode: the exact name wins, the near misses never resolve
    _, decision = await _resolve(directory, company="Müller", postcode="30001")
    assert decision.resolved is not None and decision.resolved.customer_number == "3000002"
    _, decision = await _resolve(directory, company="Mueller", postcode="30001")
    assert decision.resolved is not None and decision.resolved.customer_number == "3000002"
    # "Möller": exactly one of the two Möller/Moeller firms is "Möller" ... both fold to
    # "moeller", so both are exact and the tie-break decides
    _, decision = await _resolve(directory, company="Möller", postcode="30001")
    assert decision.resolved is None
    assert {"3000001", "3000003"} <= {c.customer_number for c in decision.needs_tie_break}
    # a fuzzy-only name ("Mülller") never resolves
    _, decision = await _resolve(directory, company="Mülller", postcode="30001")
    assert decision.resolved is None

    # street + postcode without a company: no deterministic answer
    _, decision = await _resolve(directory, street="Deichweg 5", postcode="30001")
    assert decision.resolved is None

    # twin Locations: the postcode fits both, so nothing resolves ...
    _, decision = await _resolve(directory, company="Zander Beispiel", postcode="30002")
    assert decision.resolved is None
    assert {c.location_id for c in decision.needs_tie_break} == {"904", "905"}
    # ... the street with its house number tells them apart ...
    _, decision = await _resolve(directory, company="Zander Beispiel", street="Ringweg 7")
    assert decision.resolved is not None and decision.resolved.location_id == "905"
    # ... and a house number that neither has resolves nothing
    _, decision = await _resolve(directory, company="Zander Beispiel", street="Ringweg 5")
    assert decision.resolved is None
