"""Bounded recovery of Unclassified mail; login throttling.

inbound_mail gains classify_attempts and claimed_at (see alc.worker); login_attempt
holds failed sign-ins as keyed hashes (see alc.web.throttle).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "inbound_mail",
        sa.Column("classify_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("inbound_mail", sa.Column("claimed_at", sa.DateTime(timezone=True)))

    op.create_table(
        "login_attempt",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_login_attempt_key_at", "login_attempt", ["key", "at"])


def downgrade() -> None:
    op.drop_table("login_attempt")
    op.drop_column("inbound_mail", "claimed_at")
    op.drop_column("inbound_mail", "classify_attempts")
