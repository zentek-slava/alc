"""Conversations, Order Drafts, Agent Replies and Outbound Requests.

inbound_mail gains the Conversation it belongs to (deleted with it), the bounded
processing columns of the Order Draft loop and a flag for simulated mails.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "conversation",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("thread_token", sa.String(16), nullable=False, unique=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_conversation_last_activity_at", "conversation", ["last_activity_at"])

    op.add_column(
        "inbound_mail",
        sa.Column("conversation_id", UUID, sa.ForeignKey("conversation.id", ondelete="CASCADE")),
    )
    op.add_column(
        "inbound_mail",
        sa.Column("agent_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("inbound_mail", sa.Column("agent_claimed_at", sa.DateTime(timezone=True)))
    op.add_column("inbound_mail", sa.Column("agent_handled_at", sa.DateTime(timezone=True)))
    op.add_column(
        "inbound_mail",
        sa.Column("simulated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.create_index("ix_inbound_mail_conversation", "inbound_mail", ["conversation_id"])

    op.create_table(
        "order_draft",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "conversation_id",
            UUID,
            sa.ForeignKey("conversation.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("customer_number", sa.String(64)),
        sa.Column("customer_name", sa.Text()),
        sa.Column("location_id", sa.String(64)),
        sa.Column("location_name", sa.Text()),
        sa.Column("location_address", sa.Text()),
        sa.Column("service_point", sa.String(64)),
        sa.Column("action", sa.String(32)),
        sa.Column("container", sa.Text()),
        sa.Column("waste_type", sa.Text()),
        sa.Column("quantity", sa.Integer()),
        sa.Column("requested_date", sa.Date()),
        sa.Column("notes", sa.Text()),
        sa.Column("clarification_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("details_rounds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("confirmation_rounds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("awaiting_since", sa.DateTime(timezone=True)),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "state IN ('Resolving Customer', 'Collecting Details', 'Awaiting Confirmation', "
            "'Confirmed', 'Declined', 'Stalled', 'Handed to Human')",
            name="ck_order_draft_state",
        ),
    )
    op.create_index("ix_order_draft_state", "order_draft", ["state"])

    op.create_table(
        "agent_reply",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "conversation_id",
            UUID,
            sa.ForeignKey("conversation.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("inbound_mail_id", UUID, sa.ForeignKey("inbound_mail.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("intended_recipient", sa.Text()),
        sa.Column("actual_recipient", sa.Text()),
        sa.Column("subject", sa.Text(), nullable=False, server_default=""),
        sa.Column("body_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("provider_message_id", sa.Text()),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "kind IN ('clarification', 'details', 'confirmation_request', 'confirmed', "
            "'declined', 'handed_over')",
            name="ck_agent_reply_kind",
        ),
        sa.CheckConstraint("state IN ('sent', 'refused', 'failed')", name="ck_agent_reply_state"),
    )
    op.create_index("ix_agent_reply_conversation", "agent_reply", ["conversation_id", "created_at"])
    op.create_index("ix_agent_reply_created_at", "agent_reply", ["created_at"])
    op.create_index(
        "ux_agent_reply_mail_kind",
        "agent_reply",
        ["inbound_mail_id", "kind"],
        unique=True,
        postgresql_where=sa.text("inbound_mail_id IS NOT NULL"),
    )

    op.create_table(
        "outbound_request",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "order_draft_id",
            UUID,
            sa.ForeignKey("order_draft.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("target", sa.String(32), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "target IN ('mynature', 'zentek_connect')", name="ck_outbound_request_target"
        ),
        sa.CheckConstraint("mode IN ('stubbed', 'real')", name="ck_outbound_request_mode"),
    )
    op.create_index("ix_outbound_request_created_at", "outbound_request", ["created_at"])
    op.create_index(
        "ux_outbound_request_draft_target",
        "outbound_request",
        ["order_draft_id", "target"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_table("outbound_request")
    op.drop_table("agent_reply")
    op.drop_table("order_draft")
    op.drop_index("ix_inbound_mail_conversation", table_name="inbound_mail")
    for col in (
        "simulated",
        "agent_handled_at",
        "agent_claimed_at",
        "agent_attempts",
        "conversation_id",
    ):
        op.drop_column("inbound_mail", col)
    op.drop_table("conversation")
