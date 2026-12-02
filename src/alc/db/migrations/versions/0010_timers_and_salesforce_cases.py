"""Timers: reminder Agent Replies and Salesforce Cases for Stalled Order Drafts.

agent_reply accepts the kinds 'reminder' and 'summary_resent' (the timer pass's day-3
mail). outbound_request accepts the target 'salesforce', keeps the id of the remote
record a Real request created, and records a Real request before it is sent: its state
(recorded, sending, sent, failed, unconfirmed), attempts, when a failed one is tried
again and a short reason. Existing rows are Stubbed and become 'recorded'. agent_step
accepts the outcomes 'reminded' and 'summary_resent' (the timer pass in the step log).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

OLD_KINDS = (
    "kind IN ('clarification', 'details', 'confirmation_request', 'confirmed', "
    "'declined', 'handed_over')"
)
NEW_KINDS = (
    "kind IN ('clarification', 'details', 'confirmation_request', 'confirmed', "
    "'declined', 'handed_over', 'reminder', 'summary_resent')"
)
OLD_TARGETS = "target IN ('mynature', 'zentek_connect')"
NEW_TARGETS = "target IN ('mynature', 'zentek_connect', 'salesforce')"
STATES = "state IN ('recorded', 'sending', 'sent', 'failed', 'unconfirmed')"
OLD_OUTCOMES = "outcome IN ('done', 'parked')"
NEW_OUTCOMES = "outcome IN ('done', 'parked', 'reminded', 'summary_resent')"


def upgrade() -> None:
    op.drop_constraint("ck_agent_reply_kind", "agent_reply", type_="check")
    op.create_check_constraint("ck_agent_reply_kind", "agent_reply", NEW_KINDS)
    op.drop_constraint("ck_outbound_request_target", "outbound_request", type_="check")
    op.create_check_constraint("ck_outbound_request_target", "outbound_request", NEW_TARGETS)
    op.add_column("outbound_request", sa.Column("external_id", sa.String(64)))
    op.add_column(
        "outbound_request",
        sa.Column("state", sa.String(16), nullable=False, server_default="recorded"),
    )
    op.add_column(
        "outbound_request",
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("outbound_request", sa.Column("next_attempt_at", sa.DateTime(timezone=True)))
    op.add_column("outbound_request", sa.Column("last_error", sa.String(80)))
    op.create_check_constraint("ck_outbound_request_state", "outbound_request", STATES)
    op.drop_constraint("ck_agent_step_outcome", "agent_step", type_="check")
    op.create_check_constraint("ck_agent_step_outcome", "agent_step", NEW_OUTCOMES)


def downgrade() -> None:
    op.execute("DELETE FROM agent_step WHERE outcome NOT IN ('done', 'parked')")
    op.drop_constraint("ck_agent_step_outcome", "agent_step", type_="check")
    op.create_check_constraint("ck_agent_step_outcome", "agent_step", OLD_OUTCOMES)
    op.execute("DELETE FROM outbound_request WHERE target = 'salesforce'")
    op.execute("DELETE FROM agent_reply WHERE kind IN ('reminder', 'summary_resent')")
    op.drop_constraint("ck_outbound_request_state", "outbound_request", type_="check")
    for column in ("last_error", "next_attempt_at", "attempts", "state", "external_id"):
        op.drop_column("outbound_request", column)
    op.drop_constraint("ck_outbound_request_target", "outbound_request", type_="check")
    op.create_check_constraint("ck_outbound_request_target", "outbound_request", OLD_TARGETS)
    op.drop_constraint("ck_agent_reply_kind", "agent_reply", type_="check")
    op.create_check_constraint("ck_agent_reply_kind", "agent_reply", OLD_KINDS)
