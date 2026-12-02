"""Feedback Cases, Benchmark runs and results, and the candidates the agent saw.

Feedback Cases are exempt from the retention purge: their references to the source
Inbound Mail and Conversation are ON DELETE SET NULL, so the purge nulls them and
deletes nothing else of the case. Content is pseudonymised (checklist A4) and lives only
here (ADR-0002).

A Benchmark run's estimated cost (cost_usd) is filled from llm_usage; a run that reaches
the daily language-model budget ends as 'stopped'. llm_usage accepts the purposes
'benchmark' (replays) and 'pseudonymisation' (the model pass over a Feedback Case).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()
LLM_PURPOSES = (
    "purpose IN ('classification', 'extraction', 'resolution_tiebreak', "
    "'reply_interpretation', 'embedding')"
)
LLM_PURPOSES_WITH_JOBS = (
    "purpose IN ('classification', 'extraction', 'resolution_tiebreak', "
    "'reply_interpretation', 'embedding', 'benchmark', 'pseudonymisation')"
)


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _json(name: str, default: str) -> sa.Column:
    return sa.Column(name, JSONB, nullable=False, server_default=sa.text(f"'{default}'::jsonb"))


def upgrade() -> None:
    op.create_table(
        "benchmark_run",
        sa.Column("id", UUID, primary_key=True),
        _now("created_at"),
        sa.Column("requested_by", sa.String(150), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False, server_default="in_cluster"),
        sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("prompt_version", sa.String(64)),
        _json("proposal_ids", "[]"),
        _json("knowledge_snapshot", "{}"),
        _json("totals", "{}"),
        sa.Column("progress_done", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("progress_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(14, 6)),
        sa.Column("error", sa.String(120)),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'finished', 'stopped', 'failed')",
            name="ck_benchmark_run_state",
        ),
        sa.CheckConstraint("trigger IN ('ui', 'skill', 'cli')", name="ck_benchmark_run_trigger"),
        sa.CheckConstraint("mode IN ('in_cluster', 'external')", name="ck_benchmark_run_mode"),
    )
    op.create_index("ix_benchmark_run_created_at", "benchmark_run", ["created_at"])
    op.create_index("ix_benchmark_run_state", "benchmark_run", ["state"])

    op.create_table(
        "feedback_case",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("created_by", sa.String(150), nullable=False),
        _now("created_at"),
        sa.Column("stage", sa.String(32), nullable=False),
        sa.Column("what_wrong", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("status_reason", sa.Text()),
        sa.Column("status_changed_by", sa.String(150)),
        sa.Column("status_changed_at", sa.DateTime(timezone=True)),
        sa.Column("inbound_mail_id", UUID, sa.ForeignKey("inbound_mail.id", ondelete="SET NULL")),
        sa.Column("conversation_id", UUID, sa.ForeignKey("conversation.id", ondelete="SET NULL")),
        sa.Column("pseudonymisation", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("pseudonymisation_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("claimed_at", sa.DateTime(timezone=True)),
        sa.Column("blocked_reason", sa.String(64)),
        sa.Column("replaced_count", sa.Integer()),
        sa.Column("pending_expected", JSONB),
        sa.Column("pending_note", sa.Text()),
        sa.Column("pseudonymised_input", JSONB),
        sa.Column("actual_output", JSONB),
        sa.Column("expected_output", JSONB),
        sa.Column("note", sa.Text()),
        _json("knowledge_used", "[]"),
        sa.Column("prompt_version", sa.String(64)),
        sa.Column("addressed_by_run", UUID, sa.ForeignKey("benchmark_run.id", ondelete="SET NULL")),
        sa.CheckConstraint(
            "stage IN ('classification', 'extraction', 'resolution', 'details', "
            "'reply_interpretation', 'other')",
            name="ck_feedback_case_stage",
        ),
        sa.CheckConstraint(
            "what_wrong IN ('category', 'customer_location', 'order_details', 'asking', "
            "'reply_understanding', 'other')",
            name="ck_feedback_case_what_wrong",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'addressed', 'dismissed')", name="ck_feedback_case_status"
        ),
        sa.CheckConstraint(
            "pseudonymisation IN ('pending', 'done', 'blocked')",
            name="ck_feedback_case_pseudonymisation",
        ),
        sa.CheckConstraint("char_length(note) <= 500", name="ck_feedback_case_note_length"),
    )
    op.create_index("ix_feedback_case_status", "feedback_case", ["status", "created_at"])
    op.create_index(
        "ix_feedback_case_pseudonymisation", "feedback_case", ["pseudonymisation", "created_at"]
    )

    op.create_table(
        "benchmark_result",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "run_id", UUID, sa.ForeignKey("benchmark_run.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "case_id", UUID, sa.ForeignKey("feedback_case.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("passed", sa.Boolean()),
        _json("detail", "{}"),
    )
    op.create_index(
        "ux_benchmark_result_run_case", "benchmark_result", ["run_id", "case_id"], unique=True
    )
    op.create_index("ix_benchmark_result_case", "benchmark_result", ["case_id"])

    op.create_table(
        "conversation_candidate",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "conversation_id",
            UUID,
            sa.ForeignKey("conversation.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("customer_number", sa.String(64), nullable=False),
        sa.Column("location_id", sa.String(64), nullable=False),
        sa.Column("score", sa.Float()),
        _now("seen_at"),
    )
    op.create_index(
        "ux_conversation_candidate",
        "conversation_candidate",
        ["conversation_id", "customer_number", "location_id"],
        unique=True,
    )

    _purposes(LLM_PURPOSES_WITH_JOBS)


def _purposes(check: str) -> None:
    op.drop_constraint("ck_llm_usage_purpose", "llm_usage", type_="check")
    op.create_check_constraint("ck_llm_usage_purpose", "llm_usage", check)


def downgrade() -> None:
    op.execute("DELETE FROM llm_usage WHERE purpose IN ('benchmark', 'pseudonymisation')")
    _purposes(LLM_PURPOSES)
    op.drop_table("conversation_candidate")
    op.drop_table("benchmark_result")
    op.drop_table("feedback_case")
    op.drop_table("benchmark_run")
