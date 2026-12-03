"""The Agent page: why an Order Draft was handed over, and a log of the agent's steps.

order_draft gains handed_over_reason. agent_step records each run of a LangGraph node
(node name, times, trigger, the next node and a snapshot of the draft's structured
fields); it is deleted with its Conversation.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.add_column("order_draft", sa.Column("handed_over_reason", sa.String(32)))
    op.create_table(
        "agent_step",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "conversation_id",
            UUID,
            sa.ForeignKey("conversation.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_id", UUID, nullable=False),
        sa.Column("node", sa.String(32), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("next", sa.String(32)),
        sa.Column("trigger", sa.String(32), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "draft",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.CheckConstraint("outcome IN ('done', 'parked')", name="ck_agent_step_outcome"),
    )
    op.create_index("ix_agent_step_conversation", "agent_step", ["conversation_id", "id"])
    op.create_index("ix_agent_step_finished_at", "agent_step", ["finished_at"])


def downgrade() -> None:
    op.drop_table("agent_step")
    op.drop_column("order_draft", "handed_over_reason")
