"""Knowledge Entries, their version history, Knowledge Proposals and knowledge use.

pgvector stores each entry's embedding (null until the worker has embedded the current
version); an HNSW index serves cosine-similarity retrieval, a trigram index on the title
the fallback when no embedding is available. Content lives only here (ADR-0002).

Revision ID: 27792d3d636e
Revises: 0004
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from alc.db.vector import Vector

revision = "27792d3d636e"
down_revision = "0004"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
KIND_CHECK = "kind IN ('definition', 'rule', 'example')"
APPLIES_CHECK = (
    "applies_to IN ('classification', 'extraction', 'resolution', 'reply_interpretation', 'all')"
)


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        "knowledge_entry",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("applies_to", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("embedding", Vector(1536)),
        sa.Column("created_by", sa.String(150), nullable=False),
        _now("created_at"),
        _now("updated_at"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.CheckConstraint(KIND_CHECK, name="ck_knowledge_entry_kind"),
        sa.CheckConstraint(APPLIES_CHECK, name="ck_knowledge_entry_applies_to"),
        sa.CheckConstraint("status IN ('active', 'archived')", name="ck_knowledge_entry_status"),
        sa.CheckConstraint("char_length(body) <= 2000", name="ck_knowledge_entry_body_length"),
    )
    op.create_index(
        "ix_knowledge_entry_embedding_hnsw",
        "knowledge_entry",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        "ix_knowledge_entry_title_trgm",
        "knowledge_entry",
        ["title"],
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
    )
    op.create_index("ix_knowledge_entry_status", "knowledge_entry", ["status", "applies_to"])

    op.create_table(
        "knowledge_proposal",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("entry_id", UUID, sa.ForeignKey("knowledge_entry.id", ondelete="CASCADE")),
        sa.Column("base_version", sa.Integer()),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("applies_to", sa.String(32), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False, server_default=""),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("source_ref", sa.String(64)),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("created_by", sa.String(150), nullable=False),
        _now("created_at"),
        sa.Column("decided_by", sa.String(150)),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decision_reason", sa.Text()),
        sa.CheckConstraint(KIND_CHECK, name="ck_knowledge_proposal_kind"),
        sa.CheckConstraint(APPLIES_CHECK, name="ck_knowledge_proposal_applies_to"),
        sa.CheckConstraint(
            "status IN ('open', 'approved', 'rejected')", name="ck_knowledge_proposal_status"
        ),
        sa.CheckConstraint(
            "source IN ('person', 'improvement_skill')", name="ck_knowledge_proposal_source"
        ),
    )
    op.create_index("ix_knowledge_proposal_status", "knowledge_proposal", ["status", "created_at"])

    op.create_table(
        "knowledge_entry_version",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "entry_id",
            UUID,
            sa.ForeignKey("knowledge_entry.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("applies_to", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("change", sa.String(16), nullable=False),
        sa.Column("changed_by", sa.String(150), nullable=False),
        _now("changed_at"),
        sa.Column("proposal_id", UUID, sa.ForeignKey("knowledge_proposal.id", ondelete="SET NULL")),
        sa.CheckConstraint(
            "change IN ('created', 'edited', 'archived', 'restored', 'approved')",
            name="ck_knowledge_entry_version_change",
        ),
    )
    op.create_index(
        "ux_knowledge_entry_version",
        "knowledge_entry_version",
        ["entry_id", "version"],
        unique=True,
    )

    op.create_table(
        "knowledge_use",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        _now("at"),
        sa.Column(
            "inbound_mail_id",
            UUID,
            sa.ForeignKey("inbound_mail.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("call_id", UUID, nullable=False),
        sa.Column("step", sa.String(32), nullable=False),
        sa.Column(
            "entry_id",
            UUID,
            sa.ForeignKey("knowledge_entry.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("entry_version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "step IN ('classification', 'extraction', 'resolution', 'reply_interpretation')",
            name="ck_knowledge_use_step",
        ),
    )
    op.create_index("ix_knowledge_use_entry_at", "knowledge_use", ["entry_id", "at"])
    op.create_index("ix_knowledge_use_mail", "knowledge_use", ["inbound_mail_id"])


def downgrade() -> None:
    op.drop_table("knowledge_use")
    op.drop_table("knowledge_entry_version")
    op.drop_table("knowledge_proposal")
    op.drop_table("knowledge_entry")
