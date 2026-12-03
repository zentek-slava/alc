"""The models in alc.db.models and the Alembic migrations describe the same schema."""

import asyncio

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.engine import make_url

from alc.config import Settings
from alc.db.models import Base
from alc.db.repositories import SqlUserStore
from alc.db.session import make_engine, make_sessionmaker
from alc.migrate import run as run_migrations


def _head() -> str:
    """The newest migration revision."""
    from alembic.script import ScriptDirectory

    from alc.migrate import alembic_config

    return ScriptDirectory.from_config(alembic_config()).get_current_head()


def _diff(sync_conn):
    from alc.agent.checkpoint import CHECKPOINT_TABLES

    def include_name(name, type_, parent_names):
        return not (type_ == "table" and name in CHECKPOINT_TABLES)

    ctx = MigrationContext.configure(
        sync_conn, opts={"compare_type": True, "include_name": include_name}
    )
    return compare_metadata(ctx, Base.metadata)


async def test_autogenerate_finds_no_difference(migrated):
    engine = make_engine(migrated.database_url)
    try:
        async with engine.connect() as conn:
            diff = await conn.run_sync(_diff)
    finally:
        await engine.dispose()
    assert diff == []


async def _fresh_database(base_url: str, name: str) -> str:
    admin = make_engine(base_url)
    try:
        async with admin.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()
    return make_url(base_url).set(database=name).render_as_string(hide_password=False)


async def test_concurrent_migrations_seed_the_admin_exactly_once(postgres_url):
    url = await _fresh_database(postgres_url, "alc_seed_race")
    settings = Settings(
        database_url=url, admin_username="admin", admin_password="test-only-password"
    )

    await asyncio.gather(*(run_migrations(settings) for _ in range(4)))

    engine = make_engine(url)
    try:
        assert await SqlUserStore(make_sessionmaker(engine)).count() == 1
    finally:
        await engine.dispose()


async def test_check_constraints_are_declared_in_the_models(migrated):
    """Autogenerate does not compare CHECK constraints, so compare their names directly."""
    from sqlalchemy import CheckConstraint

    engine = make_engine(migrated.database_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT rel.relname, con.conname FROM pg_constraint con "
                    "JOIN pg_class rel ON rel.oid = con.conrelid "
                    "JOIN pg_namespace ns ON ns.oid = rel.relnamespace "
                    "WHERE con.contype = 'c' AND ns.nspname = 'public'"
                )
            )
            in_database = {(table, name) for table, name in rows}
    finally:
        await engine.dispose()
    in_models = {
        (table.name, constraint.name)
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert in_database == in_models
    assert ("inbound_mail", "ck_inbound_mail_category") in in_models


async def test_upgrade_from_0009_with_data_then_down_and_up_again(postgres_url):
    """The cluster runs 0009 with real Conversations: 0010 keeps them, marks their
    Stubbed Outbound Requests `recorded`, and round-trips."""
    from alembic import command

    from alc.migrate import alembic_config

    url = await _fresh_database(postgres_url, "from_0009")
    engine = make_engine(url)

    def migrate(target: str, down: bool = False):
        def run(sync_conn):
            cfg = alembic_config()
            cfg.attributes["connection"] = sync_conn
            (command.downgrade if down else command.upgrade)(cfg, target)

        return run

    try:
        async with engine.begin() as conn:
            await conn.run_sync(migrate("0009"))
            for statement in (
                "INSERT INTO conversation (id, thread_token) VALUES "
                "('00000000-0000-0000-0000-000000000001', 'ALC-TEST00000001')",
                "INSERT INTO order_draft (id, conversation_id, state) VALUES "
                "('00000000-0000-0000-0000-000000000002', "
                "'00000000-0000-0000-0000-000000000001', 'Confirmed')",
                "INSERT INTO outbound_request (id, order_draft_id, target, mode, payload) "
                "VALUES ('00000000-0000-0000-0000-000000000003', "
                "'00000000-0000-0000-0000-000000000002', 'mynature', 'stubbed', '{}')",
            ):
                await conn.execute(text(statement))
        async with engine.begin() as conn:
            await conn.run_sync(migrate("head"))
            row = (
                await conn.execute(
                    text("SELECT state, attempts, external_id FROM outbound_request")
                )
            ).one()
            assert tuple(row) == ("recorded", 0, None)
            version = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert version == _head()  # review fixes: final Draft States kept
        async with engine.begin() as conn:
            await conn.run_sync(migrate("0009", down=True))
            await conn.run_sync(migrate("head"))
            assert await conn.scalar(text("SELECT count(*) FROM outbound_request")) == 1
    finally:
        await engine.dispose()


async def test_upgrade_from_0010_the_clusters_state_keeps_data_and_round_trips(postgres_url):
    """From 0010: 0011 (burst mail, scaling samples), 0012 (Feedback Cases, Benchmark,
    job purposes in llm_usage) and 0013 keep existing rows and round-trip."""
    from alembic import command

    from alc.migrate import alembic_config

    url = await _fresh_database(postgres_url, "from_0010")
    engine = make_engine(url)

    def migrate(target: str, down: bool = False):
        def run(sync_conn):
            cfg = alembic_config()
            cfg.attributes["connection"] = sync_conn
            (command.downgrade if down else command.upgrade)(cfg, target)

        return run

    try:
        async with engine.begin() as conn:
            await conn.run_sync(migrate("0010"))
            await conn.execute(
                text(
                    "INSERT INTO inbound_mail (id, graph_id, internet_message_id, subject, "
                    "body_text, received_at) VALUES ('00000000-0000-0000-0000-000000000011', "
                    "'g', '<m@x.invalid>', 's', 'b', now())"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO llm_usage (purpose, model, outcome, estimated_cost_usd) "
                    "VALUES ('classification', 'm', 'ok', 0.01)"
                )
            )
        async with engine.begin() as conn:
            await conn.run_sync(migrate("head"))
            assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == _head()
            assert await conn.scalar(text("SELECT load_test FROM inbound_mail")) is False
            await conn.execute(
                text(
                    "INSERT INTO llm_usage (purpose, model, outcome) VALUES "
                    "('benchmark', 'm', 'ok'), ('pseudonymisation', 'm', 'ok')"
                )
            )
        async with engine.begin() as conn:
            await conn.run_sync(migrate("0010", down=True))
            assert await conn.scalar(text("SELECT count(*) FROM llm_usage")) == 1
            await conn.run_sync(migrate("head"))
            assert await conn.scalar(text("SELECT count(*) FROM inbound_mail")) == 1
    finally:
        await engine.dispose()


async def test_upgrade_from_0012_the_clusters_state_keeps_final_drafts_final(postgres_url):
    """The cluster runs 0012: 0013 adds the final-Draft-State trigger and the "follows"
    index without touching rows; a final draft can no longer change its Draft State,
    other drafts and other columns still can; it round-trips to 0012."""
    from alembic import command
    from sqlalchemy.exc import DBAPIError

    from alc.migrate import alembic_config

    url = await _fresh_database(postgres_url, "from_0012")
    engine = make_engine(url)

    def migrate(target: str, down: bool = False):
        def run(sync_conn):
            cfg = alembic_config()
            cfg.attributes["connection"] = sync_conn
            (command.downgrade if down else command.upgrade)(cfg, target)

        return run

    final = "00000000-0000-0000-0000-000000000022"
    open_one = "00000000-0000-0000-0000-000000000024"
    try:
        async with engine.begin() as conn:
            await conn.run_sync(migrate("0012"))
            for statement in (
                "INSERT INTO conversation (id, thread_token) VALUES "
                "('00000000-0000-0000-0000-000000000021', 'ALC-TEST00000021'), "
                "('00000000-0000-0000-0000-000000000023', 'ALC-TEST00000023')",
                "INSERT INTO order_draft (id, conversation_id, state) VALUES "
                "(:final, '00000000-0000-0000-0000-000000000021', 'Stalled'), "
                "(:open, '00000000-0000-0000-0000-000000000023', 'Collecting Details')",
            ):
                await conn.execute(text(statement), {"final": final, "open": open_one})
        async with engine.begin() as conn:
            await conn.run_sync(migrate("head"))
            assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == _head()
            assert await conn.scalar(text("SELECT count(*) FROM order_draft")) == 2
            await conn.execute(
                text("UPDATE order_draft SET state = 'Handed to Human' WHERE id = :id"),
                {"id": open_one},
            )
            await conn.execute(
                text("UPDATE order_draft SET notes = NULL WHERE id = :id"), {"id": final}
            )
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE order_draft SET state = 'Confirmed' WHERE id = :id"),
                    {"id": final},
                )
            raise AssertionError("a final Draft State was left")
        except DBAPIError as exc:
            assert "is final" in str(exc.orig)
        async with engine.begin() as conn:
            await conn.run_sync(migrate("0012", down=True))
            await conn.run_sync(migrate("head"))
            states = (await conn.execute(text("SELECT state FROM order_draft ORDER BY id"))).all()
            assert [s for (s,) in states] == ["Stalled", "Handed to Human"]
    finally:
        await engine.dispose()


async def test_upgrade_from_0013_feedback_cases_keep_the_day_and_a_longer_note(postgres_url):
    """0014: a stored case keeps its mail's received day (Europe/Berlin, at noon), not
    the minute; a pseudonymised note may be longer than the 500 characters a person
    types (placeholders are longer than some real values). Round-trips to 0013, where
    a longer note is cut back to 500."""
    from alembic import command

    from alc.migrate import alembic_config

    url = await _fresh_database(postgres_url, "from_0013")
    engine = make_engine(url)

    def migrate(target: str, down: bool = False):
        def run(sync_conn):
            cfg = alembic_config()
            cfg.attributes["connection"] = sync_conn
            (command.downgrade if down else command.upgrade)(cfg, target)

        return run

    case = "00000000-0000-0000-0000-000000000031"
    stored = (
        '{"mail": {"subject": "Tausch", "body": "Bitte tauschen.", '
        '"received_at": "2026-11-30T23:30:00+00:00", "is_reply": false}}'
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(migrate("0013"))
            await conn.execute(
                text(
                    "INSERT INTO feedback_case (id, created_by, stage, what_wrong, "
                    "pseudonymisation, pseudonymised_input, note) VALUES (:id, 'admin', "
                    "'details', 'order_details', 'done', CAST(:input AS jsonb), 'kurz'), "
                    "('00000000-0000-0000-0000-000000000032', 'admin', 'other', 'other', "
                    "'blocked', NULL, NULL)"
                ),
                {"id": case, "input": stored},
            )
        async with engine.begin() as conn:
            await conn.run_sync(migrate("head"))
            received = await conn.scalar(
                text(
                    "SELECT pseudonymised_input->'mail'->>'received_at' FROM feedback_case "
                    "WHERE id = :id"
                ),
                {"id": case},
            )
            assert received == "2026-12-01T12:00:00+01:00"  # Berlin day, at noon
            await conn.execute(
                text("UPDATE feedback_case SET note = :note WHERE id = :id"),
                {"note": "x" * 2000, "id": case},
            )
        async with engine.begin() as conn:
            await conn.run_sync(migrate("0013", down=True))
            assert (
                await conn.scalar(text("SELECT max(char_length(note)) FROM feedback_case")) == 500
            )
            await conn.run_sync(migrate("head"))
            assert await conn.scalar(text("SELECT count(*) FROM feedback_case")) == 2
    finally:
        await engine.dispose()
