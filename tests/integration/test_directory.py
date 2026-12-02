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
