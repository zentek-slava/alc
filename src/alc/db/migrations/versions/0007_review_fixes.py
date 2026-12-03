"""Review fixes: which summary a confirmation answers, and follow-up mail.

agent_reply gains summary_hash (the Order Draft fields a confirmation request showed).
inbound_mail gains follows_conversation_id: a mail carrying the thread token of a
finished Conversation is classified as a new mail and only links back to it.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_reply", sa.Column("summary_hash", sa.String(64)))
    op.add_column(
        "inbound_mail",
        sa.Column(
            "follows_conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("conversation.id", ondelete="SET NULL"),
        ),
    )


def downgrade() -> None:
    op.drop_column("inbound_mail", "follows_conversation_id")
    op.drop_column("agent_reply", "summary_hash")
