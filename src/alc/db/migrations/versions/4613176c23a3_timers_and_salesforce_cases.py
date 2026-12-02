"""Timers: reminder Agent Replies and Salesforce Cases for Stalled Order Drafts.

agent_reply accepts the kind 'reminder'; outbound_request accepts the target
'salesforce' and keeps the id of the remote record a Real request created.

Revision ID: 4613176c23a3
Revises: 0004
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op

revision = "4613176c23a3"
down_revision = "0004"
branch_labels = None
depends_on = None

OLD_KINDS = (
    "kind IN ('clarification', 'details', 'confirmation_request', 'confirmed', "
    "'declined', 'handed_over')"
)
NEW_KINDS = (
    "kind IN ('clarification', 'details', 'confirmation_request', 'confirmed', "
    "'declined', 'handed_over', 'reminder')"
)
OLD_TARGETS = "target IN ('mynature', 'zentek_connect')"
NEW_TARGETS = "target IN ('mynature', 'zentek_connect', 'salesforce')"


def upgrade() -> None:
    op.drop_constraint("ck_agent_reply_kind", "agent_reply", type_="check")
    op.create_check_constraint("ck_agent_reply_kind", "agent_reply", NEW_KINDS)
    op.drop_constraint("ck_outbound_request_target", "outbound_request", type_="check")
    op.create_check_constraint("ck_outbound_request_target", "outbound_request", NEW_TARGETS)
    op.add_column("outbound_request", sa.Column("external_id", sa.String(64)))


def downgrade() -> None:
    op.execute("DELETE FROM outbound_request WHERE target = 'salesforce'")
    op.execute("DELETE FROM agent_reply WHERE kind = 'reminder'")
    op.drop_column("outbound_request", "external_id")
    op.drop_constraint("ck_outbound_request_target", "outbound_request", type_="check")
    op.create_check_constraint("ck_outbound_request_target", "outbound_request", OLD_TARGETS)
    op.drop_constraint("ck_agent_reply_kind", "agent_reply", type_="check")
    op.create_check_constraint("ck_agent_reply_kind", "agent_reply", OLD_KINDS)
