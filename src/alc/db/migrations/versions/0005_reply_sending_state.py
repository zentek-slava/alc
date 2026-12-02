"""Agent Replies are recorded as `sending` before they are sent; a retry that finds one
still `sending` marks it `unconfirmed` instead of sending it again.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-02
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

STATES = "state IN ('sending', 'sent', 'refused', 'failed', 'unconfirmed')"
OLD_STATES = "state IN ('sent', 'refused', 'failed')"


def upgrade() -> None:
    op.drop_constraint("ck_agent_reply_state", "agent_reply", type_="check")
    op.create_check_constraint("ck_agent_reply_state", "agent_reply", STATES)


def downgrade() -> None:
    op.execute("UPDATE agent_reply SET state = 'failed' WHERE state IN ('sending', 'unconfirmed')")
    op.drop_constraint("ck_agent_reply_state", "agent_reply", type_="check")
    op.create_check_constraint("ck_agent_reply_state", "agent_reply", OLD_STATES)
