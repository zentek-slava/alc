"""Feedback Cases keep the received day, not the minute; a pseudonymised note may grow.

A stored case's mail keeps only its received day in Europe/Berlin, at noon (what the
Benchmark replay reads: date and weekday); existing cases are rewritten the same way
(not reversible). The note's limit is raised from 500 to 4,000 characters: a person
types at most 500, and pseudonymisation can make it longer (placeholders are longer
than some of the values they replace), which used to block the case.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-03
"""

from datetime import datetime, time
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

BERLIN = ZoneInfo("Europe/Berlin")


def _day(value: str) -> str:
    day = datetime.fromisoformat(value).astimezone(BERLIN).date()
    return datetime.combine(day, time(12), tzinfo=BERLIN).isoformat()


def upgrade() -> None:
    op.drop_constraint("ck_feedback_case_note_length", "feedback_case", type_="check")
    op.create_check_constraint(
        "ck_feedback_case_note_length", "feedback_case", "char_length(note) <= 4000"
    )
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, pseudonymised_input->'mail'->>'received_at' FROM feedback_case "
            "WHERE pseudonymised_input->'mail'->>'received_at' IS NOT NULL"
        )
    ).all()
    for case_id, received in rows:
        conn.execute(
            sa.text(
                "UPDATE feedback_case SET pseudonymised_input = jsonb_set("
                "pseudonymised_input, '{mail,received_at}', to_jsonb(CAST(:day AS text))) "
                "WHERE id = :id"
            ),
            {"day": _day(received), "id": case_id},
        )


def downgrade() -> None:
    op.execute("UPDATE feedback_case SET note = left(note, 500) WHERE char_length(note) > 500")
    op.drop_constraint("ck_feedback_case_note_length", "feedback_case", type_="check")
    op.create_check_constraint(
        "ck_feedback_case_note_length", "feedback_case", "char_length(note) <= 500"
    )
