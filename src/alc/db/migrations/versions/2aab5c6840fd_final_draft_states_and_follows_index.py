"""No final Draft State is left; mails that follow a Conversation are indexed.

A trigger on order_draft refuses any change of `state` away from a final Draft State
(Confirmed, Declined, Stalled, Handed to Human), whatever wrote it: the same rule as
SqlConversationStore.update_draft, enforced in the database too. inbound_mail gets an
index on follows_conversation_id (the "follows" link of mails that arrive after a
Conversation ended).

Revision ID: 2aab5c6840fd
Revises: 0010
Create Date: 2026-12-02
"""

from alembic import op

revision = "2aab5c6840fd"
down_revision = "0010"
branch_labels = None
depends_on = None

FUNCTION = """
CREATE OR REPLACE FUNCTION order_draft_final_state_kept() RETURNS trigger AS $$
BEGIN
  IF OLD.state IN ('Confirmed', 'Declined', 'Stalled', 'Handed to Human')
     AND NEW.state IS DISTINCT FROM OLD.state THEN
    RAISE EXCEPTION 'order_draft % is final (%): its Draft State cannot change',
      OLD.id, OLD.state USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""
TRIGGER = """
CREATE TRIGGER tr_order_draft_final_state_kept
BEFORE UPDATE OF state ON order_draft
FOR EACH ROW EXECUTE FUNCTION order_draft_final_state_kept()
"""


def upgrade() -> None:
    op.execute(FUNCTION)
    op.execute(TRIGGER)
    op.create_index(
        "ix_inbound_mail_follows_conversation_id", "inbound_mail", ["follows_conversation_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_inbound_mail_follows_conversation_id", table_name="inbound_mail")
    op.execute("DROP TRIGGER IF EXISTS tr_order_draft_final_state_kept ON order_draft")
    op.execute("DROP FUNCTION IF EXISTS order_draft_final_state_kept()")
