"""A final Order Draft keeps every field, not only its Draft State.

The trigger from 0013 refused only a change of `state` away from a final Draft State
(Confirmed, Declined, Stalled, Handed to Human). It now refuses any change to a final
draft's row, whatever wrote it, except `updated_at` and clearing `awaiting_since`
(the "Wait for the Sender" step clears it; a final draft never waits). The end-reply
path writes nothing after the transition: the fields an end needs (`confirmed_at`,
`handed_over_reason`, `awaiting_since`) are written in the same update as the state.
Same rule as SqlConversationStore.update_draft.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-03
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

FINAL = "('Confirmed', 'Declined', 'Stalled', 'Handed to Human')"

FUNCTION = f"""
CREATE OR REPLACE FUNCTION order_draft_final_state_kept() RETURNS trigger AS $$
BEGIN
  IF OLD.state IN {FINAL}
     AND (NEW.state IS DISTINCT FROM OLD.state
          OR (NEW.awaiting_since IS NOT NULL
              AND NEW.awaiting_since IS DISTINCT FROM OLD.awaiting_since)
          OR (to_jsonb(NEW) - 'updated_at' - 'awaiting_since')
             IS DISTINCT FROM (to_jsonb(OLD) - 'updated_at' - 'awaiting_since')) THEN
    RAISE EXCEPTION 'order_draft % is final (%): it cannot change',
      OLD.id, OLD.state USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""
TRIGGER = """
CREATE TRIGGER tr_order_draft_final_state_kept
BEFORE UPDATE ON order_draft
FOR EACH ROW EXECUTE FUNCTION order_draft_final_state_kept()
"""

# 0013's versions, restored on downgrade.
FUNCTION_0013 = f"""
CREATE OR REPLACE FUNCTION order_draft_final_state_kept() RETURNS trigger AS $$
BEGIN
  IF OLD.state IN {FINAL}
     AND NEW.state IS DISTINCT FROM OLD.state THEN
    RAISE EXCEPTION 'order_draft % is final (%): its Draft State cannot change',
      OLD.id, OLD.state USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""
TRIGGER_0013 = """
CREATE TRIGGER tr_order_draft_final_state_kept
BEFORE UPDATE OF state ON order_draft
FOR EACH ROW EXECUTE FUNCTION order_draft_final_state_kept()
"""
DROP_TRIGGER = "DROP TRIGGER IF EXISTS tr_order_draft_final_state_kept ON order_draft"


def upgrade() -> None:
    op.execute(FUNCTION)
    op.execute(DROP_TRIGGER)
    op.execute(TRIGGER)


def downgrade() -> None:
    op.execute(FUNCTION_0013)
    op.execute(DROP_TRIGGER)
    op.execute(TRIGGER_0013)
