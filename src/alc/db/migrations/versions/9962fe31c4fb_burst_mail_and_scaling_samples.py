"""The scaling proof: burst mail and a small time series of queue depth and workers.

inbound_mail gains load_test: synthetic Inbound Mails from the "Send a burst of test
mail" developer tool. The worker categorises them with a stand-in (no language model)
and never starts a Conversation for them.

scaling_sample holds one row per 10 s written by the scheduler: the queue depth and the
number of running workers. No personal data; rows older than 24 hours are deleted.

Revision ID: 9962fe31c4fb
Revises: 0006
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op

revision = "9962fe31c4fb"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "inbound_mail",
        sa.Column("load_test", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.create_index(
        "ix_inbound_mail_load_test",
        "inbound_mail",
        ["received_at"],
        postgresql_where=sa.text("load_test"),
    )
    op.create_table(
        "scaling_sample",
        sa.Column("at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("queue_depth", sa.Integer()),
        sa.Column("workers", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("scaling_sample")
    op.drop_index("ix_inbound_mail_load_test", table_name="inbound_mail")
    op.drop_column("inbound_mail", "load_test")
