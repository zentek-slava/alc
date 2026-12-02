"""Language-model usage and the daily budget (issue #12); agent steps get a key.

llm_usage: one row per model call (purpose, model, tokens, estimated cost, outcome,
and the Conversation, Inbound Mail and agent step it served; no prompt or response
text). Its links are set to null when the Conversation or mail is purged; the row is
kept. app_setting holds settings changed in the UI (the daily budget, the token cap).
agent_step.step_key and knowledge_use.agent_step_key tie calls and knowledge use to
the step they happened in.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.add_column("agent_step", sa.Column("step_key", UUID))
    op.create_index("ix_agent_step_step_key", "agent_step", ["step_key"])
    op.add_column("knowledge_use", sa.Column("agent_step_key", UUID))
    op.create_table(
        "llm_usage",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cached_input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated_cost_usd", sa.Numeric(14, 6)),
        sa.Column("conversation_id", UUID, sa.ForeignKey("conversation.id", ondelete="SET NULL")),
        sa.Column("inbound_mail_id", UUID, sa.ForeignKey("inbound_mail.id", ondelete="SET NULL")),
        sa.Column("agent_step_key", UUID),
        sa.Column("outcome", sa.String(8), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('classification', 'extraction', 'resolution_tiebreak', "
            "'reply_interpretation', 'embedding')",
            name="ck_llm_usage_purpose",
        ),
        sa.CheckConstraint("outcome IN ('ok', 'error')", name="ck_llm_usage_outcome"),
    )
    op.create_index("ix_llm_usage_at", "llm_usage", ["at"])
    op.create_index("ix_llm_usage_conversation", "llm_usage", ["conversation_id"])
    op.create_index("ix_llm_usage_mail", "llm_usage", ["inbound_mail_id"])
    op.create_index("ix_llm_usage_step", "llm_usage", ["agent_step_key"])
    op.create_table(
        "app_setting",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column("updated_by", sa.String(150), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    op.drop_table("app_setting")
    op.drop_table("llm_usage")
    op.drop_column("knowledge_use", "agent_step_key")
    op.drop_index("ix_agent_step_step_key", table_name="agent_step")
    op.drop_column("agent_step", "step_key")
