"""Initial schema: inbound_mail, app_user, audit_log, component_status.

Revision ID: 0001
Revises:
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inbound_mail",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("graph_id", sa.Text(), nullable=False),
        sa.Column("internet_message_id", sa.Text(), nullable=False, unique=True),
        sa.Column("graph_conversation_id", sa.Text()),
        sa.Column("sender_address", sa.Text()),
        sa.Column("sender_name", sa.Text()),
        sa.Column("subject", sa.Text(), nullable=False, server_default=""),
        sa.Column("body_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("category", sa.String(64)),
        sa.Column("category_confidence", sa.Float()),
        sa.Column("category_reason", sa.Text()),
        sa.Column("classified_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "category IS NULL OR category IN ('New Order Request', 'Order Change/Cancellation', "
            "'Reklamation', 'General Inquiry', 'Not Relevant')",
            name="ck_inbound_mail_category",
        ),
        sa.CheckConstraint(
            "category_confidence IS NULL "
            "OR (category_confidence >= 0 AND category_confidence <= 1)",
            name="ck_inbound_mail_confidence",
        ),
    )
    op.create_index("ix_inbound_mail_received_at", "inbound_mail", ["received_at"])
    op.create_index(
        "ix_inbound_mail_unclassified",
        "inbound_mail",
        ["received_at"],
        postgresql_where=sa.text("category IS NULL"),
    )

    op.create_table(
        "app_user",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("username", sa.String(150), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor", sa.String(150), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("subject_type", sa.String(64)),
        sa.Column("subject_id", sa.String(64)),
        sa.Column(
            "detail",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_index("ix_audit_log_at", "audit_log", ["at"])
    op.create_index("ix_audit_log_subject", "audit_log", ["subject_type", "subject_id"])

    op.create_table(
        "component_status",
        sa.Column("component", sa.String(64), primary_key=True),
        sa.Column("instance", sa.String(253), primary_key=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column("last_ok_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('online', 'degraded', 'offline', 'unknown')",
            name="ck_component_status_state",
        ),
    )


def downgrade() -> None:
    op.drop_table("component_status")
    op.drop_table("audit_log")
    op.drop_table("app_user")
    op.drop_table("inbound_mail")
