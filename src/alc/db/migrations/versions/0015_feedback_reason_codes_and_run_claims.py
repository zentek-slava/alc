"""Dismiss reasons are fixed codes; a Benchmark run has a claim and an attempt count.

A Feedback Case is exempt from the retention purge and its dismiss reason is not
pseudonymised, so the reason is one of a fixed set of codes (alc.domain.feedback
DISMISS_REASONS), never free text. Free text written before is replaced by `other`; it
cannot be restored on downgrade.

benchmark_run.claim_token identifies the worker's current claim of a running run: only
that claim may save results, send heartbeats, finish or hand the run back.
benchmark_run.attempts counts claims that did not end cleanly; a run handed back on
shutdown gives its attempt back (alc.db.feedback.MAX_RUN_ATTEMPTS).

Revision ID: 0015
Revises: 0013
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015"
down_revision = "0013"
branch_labels = None
depends_on = None

REASONS = "'duplicate', 'not_a_mistake', 'cannot_be_fixed', 'out_of_scope', 'test_mail', 'other'"
REASON_CHECK = f"status_reason IN ({REASONS})"


def upgrade() -> None:
    op.execute(
        "UPDATE feedback_case SET status_reason = 'other' "  # noqa: S608 - fixed codes only
        f"WHERE status_reason IS NOT NULL AND status_reason NOT IN ({REASONS})"
    )
    op.create_check_constraint("ck_feedback_case_status_reason", "feedback_case", REASON_CHECK)
    op.add_column("benchmark_run", sa.Column("claim_token", postgresql.UUID(as_uuid=True)))
    op.add_column(
        "benchmark_run",
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("benchmark_run", "attempts")
    op.drop_column("benchmark_run", "claim_token")
    op.drop_constraint("ck_feedback_case_status_reason", "feedback_case", type_="check")
