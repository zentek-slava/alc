"""Dismiss reasons are fixed codes.

A Feedback Case is exempt from the retention purge and its dismiss reason is not
pseudonymised, so the reason is one of a fixed set of codes (alc.domain.feedback
DISMISS_REASONS), never free text. Free text written before is replaced by `other`; it
cannot be restored on downgrade.

Revision ID: 0015
Revises: 0013
Create Date: 2026-12-03
"""

from alembic import op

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


def downgrade() -> None:
    op.drop_constraint("ck_feedback_case_status_reason", "feedback_case", type_="check")
