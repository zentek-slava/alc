"""SQLAlchemy models. Schema changes go through Alembic (src/alc/db/migrations).

Everything the migrations create (indexes, CHECK constraints) is declared here too, so
`alembic check` / autogenerate stays clean (tests/integration/test_schema.py).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from alc.db.vector import Vector
from alc.domain.knowledge import EMBEDDING_DIMS

CATEGORY_CHECK = (
    "category IS NULL OR category IN ('New Order Request', 'Order Change/Cancellation', "
    "'Reklamation', 'General Inquiry', 'Not Relevant')"
)


class Base(DeclarativeBase):
    pass


class InboundMailRow(Base):
    __tablename__ = "inbound_mail"
    __table_args__ = (
        CheckConstraint(CATEGORY_CHECK, name="ck_inbound_mail_category"),
        CheckConstraint(
            "category_confidence IS NULL "
            "OR (category_confidence >= 0 AND category_confidence <= 1)",
            name="ck_inbound_mail_confidence",
        ),
        Index("ix_inbound_mail_received_at", "received_at"),
        Index("ix_inbound_mail_follows_conversation_id", "follows_conversation_id"),
        Index(
            "ix_inbound_mail_unclassified",
            "received_at",
            postgresql_where=text("category IS NULL"),
        ),
        Index("ix_inbound_mail_conversation", "conversation_id"),
        Index("ix_inbound_mail_load_test", "received_at", postgresql_where=text("load_test")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    graph_id: Mapped[str] = mapped_column(Text, nullable=False)
    internet_message_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    graph_conversation_id: Mapped[str | None] = mapped_column(Text)
    sender_address: Mapped[str | None] = mapped_column(Text)
    sender_name: Mapped[str | None] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    body_text: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    category: Mapped[str | None] = mapped_column(String(64))
    category_confidence: Mapped[float | None] = mapped_column(Float)
    category_reason: Mapped[str | None] = mapped_column(Text)
    classified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Bounded recovery (alc.worker): LLM calls spent so far, and when a worker last
    # claimed the mail for one.
    classify_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The Conversation this mail belongs to (a New Order Request starts one; a reply whose
    # subject carries its thread token is attached). Deleted with the Conversation.
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversation.id", ondelete="CASCADE")
    )
    # The Order Draft loop's bounded processing (alc.agent): attempts, claim, done.
    agent_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    agent_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    agent_handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Created by the "Simulate Sender reply" dev tool, not read from the mailbox.
    simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Carries the thread token of a Conversation that had already finished: the mail is a
    # new one (classified normally) and only links back to that Conversation.
    follows_conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversation.id", ondelete="SET NULL")
    )
    # Burst mail from the "Send a burst of test mail" dev tool (also simulated): categorised
    # by a stand-in, never part of a Conversation (alc.worker, alc.domain.burst).
    load_test: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


class AppUserRow(Base):
    __tablename__ = "app_user"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(String(150), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AuditLogRow(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_at", "at"),
        Index("ix_audit_log_subject", "subject_type", "subject_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    actor: Mapped[str] = mapped_column(String(150), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_type: Mapped[str | None] = mapped_column(String(64))
    subject_id: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )


class ComponentStatusRow(Base):
    __tablename__ = "component_status"
    __table_args__ = (
        CheckConstraint(
            "state IN ('online', 'degraded', 'offline', 'unknown')",
            name="ck_component_status_state",
        ),
    )

    component: Mapped[str] = mapped_column(String(64), primary_key=True)
    instance: Mapped[str] = mapped_column(String(253), primary_key=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LoginAttemptRow(Base):
    """A failed sign-in, for throttling. `key` is a keyed hash (HMAC) of the lower-cased
    username or of the client IP, never the raw value. Pruned by the scheduler."""

    __tablename__ = "login_attempt"
    __table_args__ = (Index("ix_login_attempt_key_at", "key", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    key: Mapped[str] = mapped_column(String(80), nullable=False)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# --- Location directory (ADR-0005) ------------------------------------------------------

TRGM_COLUMNS = (
    "customer_name",
    "customer_name_2",
    "location_name",
    "location_street",
    "location_city",
)


class DirectoryEntryRow(Base):
    """One service point (LEISTUNGSORT_NR) with its most recent order. No contact data:
    contact persons, Disposer e-mail addresses, phones and addresses are dropped at import."""

    __tablename__ = "directory_entry"
    __table_args__ = (
        *(
            Index(
                f"ix_directory_entry_{col}_trgm",
                col,
                postgresql_using="gin",
                postgresql_ops={col: "gin_trgm_ops"},
            )
            for col in TRGM_COLUMNS
        ),
        Index("ix_directory_entry_postcode", "location_postcode"),
        Index("ix_directory_entry_location", "customer_number", "location_id"),
        Index("ix_directory_entry_last_seen_at", "last_seen_at"),
    )

    service_point: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_number: Mapped[str | None] = mapped_column(String(64))
    customer_name: Mapped[str | None] = mapped_column(Text)
    customer_name_2: Mapped[str | None] = mapped_column(Text)
    location_id: Mapped[str | None] = mapped_column(String(64))
    location_number: Mapped[str | None] = mapped_column(String(64))
    location_name: Mapped[str | None] = mapped_column(Text)
    location_street: Mapped[str | None] = mapped_column(Text)
    location_postcode: Mapped[str | None] = mapped_column(String(16))
    location_city: Mapped[str | None] = mapped_column(Text)
    location_country: Mapped[str | None] = mapped_column(Text)
    container: Mapped[str | None] = mapped_column(Text)
    container_number: Mapped[str | None] = mapped_column(String(64))
    waste_type: Mapped[str | None] = mapped_column(Text)
    waste_type_number: Mapped[str | None] = mapped_column(String(64))
    avv_code: Mapped[str | None] = mapped_column(String(32))
    avv_description: Mapped[str | None] = mapped_column(Text)
    order_type: Mapped[str | None] = mapped_column(Text)
    rhythm: Mapped[str | None] = mapped_column(Text)
    commissioned_disposer_number: Mapped[str | None] = mapped_column(String(64))
    commissioned_disposer_name: Mapped[str | None] = mapped_column(Text)
    performing_disposer_number: Mapped[str | None] = mapped_column(String(64))
    performing_disposer_name: Mapped[str | None] = mapped_column(Text)
    last_order_number: Mapped[str | None] = mapped_column(String(16))
    last_order_action: Mapped[str | None] = mapped_column(Text)
    last_order_date: Mapped[date | None] = mapped_column(Date)
    last_planned_quantity: Mapped[int | None] = mapped_column(Integer)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DirectoryScanStateRow(Base):
    """The directory refresh's persisted cursor (a single row, id 1)."""

    __tablename__ = "directory_scan_state"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    cursor: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)


# --- Conversations and Order Drafts ------------------------------------------------------

DRAFT_STATE_CHECK = (
    "state IN ('Resolving Customer', 'Collecting Details', 'Awaiting Confirmation', "
    "'Confirmed', 'Declined', 'Stalled', 'Handed to Human')"
)
REPLY_KIND_CHECK = (
    "kind IN ('clarification', 'details', 'confirmation_request', 'confirmed', "
    "'declined', 'handed_over', 'reminder', 'summary_resent')"
)
OUTBOUND_TARGET_CHECK = "target IN ('mynature', 'zentek_connect', 'salesforce')"
OUTBOUND_STATE_CHECK = "state IN ('recorded', 'sending', 'sent', 'failed', 'unconfirmed')"


class ConversationRow(Base):
    __tablename__ = "conversation"
    __table_args__ = (Index("ix_conversation_last_activity_at", "last_activity_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    thread_token: Mapped[str] = mapped_column(String(16), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OrderDraftRow(Base):
    __tablename__ = "order_draft"
    __table_args__ = (
        CheckConstraint(DRAFT_STATE_CHECK, name="ck_order_draft_state"),
        Index("ix_order_draft_state", "state"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversation.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    customer_number: Mapped[str | None] = mapped_column(String(64))
    customer_name: Mapped[str | None] = mapped_column(Text)
    location_id: Mapped[str | None] = mapped_column(String(64))
    location_name: Mapped[str | None] = mapped_column(Text)
    location_address: Mapped[str | None] = mapped_column(Text)
    service_point: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str | None] = mapped_column(String(32))
    container: Mapped[str | None] = mapped_column(Text)
    waste_type: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[int | None] = mapped_column(Integer)
    requested_date: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    clarification_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    details_rounds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    confirmation_rounds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    awaiting_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handed_over_reason: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


REPLY_STATE_CHECK = "state IN ('sending', 'sent', 'refused', 'failed', 'unconfirmed')"


class AgentReplyRow(Base):
    __tablename__ = "agent_reply"
    __table_args__ = (
        CheckConstraint(REPLY_KIND_CHECK, name="ck_agent_reply_kind"),
        CheckConstraint(REPLY_STATE_CHECK, name="ck_agent_reply_state"),
        Index("ix_agent_reply_conversation", "conversation_id", "created_at"),
        Index("ix_agent_reply_created_at", "created_at"),
        # One reply of a kind per Inbound Mail: a redelivered mail cannot send it twice.
        Index(
            "ux_agent_reply_mail_kind",
            "inbound_mail_id",
            "kind",
            unique=True,
            postgresql_where=text("inbound_mail_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversation.id", ondelete="CASCADE"), nullable=False
    )
    # The Inbound Mail this reply answers.
    inbound_mail_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inbound_mail.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    intended_recipient: Mapped[str | None] = mapped_column(Text)
    actual_recipient: Mapped[str | None] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    body_text: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    provider_message_id: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # A confirmation request: fingerprint of the Order Draft fields it summarised
    # (alc.domain.orders.summary_fingerprint); a confirmation counts only for a match.
    summary_hash: Mapped[str | None] = mapped_column(String(64))


class OutboundRequestRow(Base):
    __tablename__ = "outbound_request"
    __table_args__ = (
        CheckConstraint(OUTBOUND_TARGET_CHECK, name="ck_outbound_request_target"),
        CheckConstraint("mode IN ('stubbed', 'real')", name="ck_outbound_request_mode"),
        CheckConstraint(OUTBOUND_STATE_CHECK, name="ck_outbound_request_state"),
        Index("ix_outbound_request_created_at", "created_at"),
        Index("ux_outbound_request_draft_target", "order_draft_id", "target", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_draft_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("order_draft.id", ondelete="CASCADE"), nullable=False
    )
    target: Mapped[str] = mapped_column(String(32), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # The remote record a Real request created (the Salesforce Case id).
    external_id: Mapped[str | None] = mapped_column(String(64))
    # Record-before-send for a Real request (alc.domain.orders.OutboundState).
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="recorded", server_default="recorded"
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(80))


# done, parked (a LangGraph node run); reminded, summary_resent (the scheduler's timer
# pass mailed the Sender while the graph waits; alc.timers).
AGENT_STEP_OUTCOME_CHECK = "outcome IN ('done', 'parked', 'reminded', 'summary_resent')"


class AgentStepRow(Base):
    """One step of the Order Draft loop (a LangGraph node run), for the Agent page.

    Holds node names, times, what triggered the run and a snapshot of the Order Draft's
    structured fields after the step: no mail text, no notes, no reply bodies. Deleted
    with its Conversation (retention purge)."""

    __tablename__ = "agent_step"
    __table_args__ = (
        CheckConstraint(AGENT_STEP_OUTCOME_CHECK, name="ck_agent_step_outcome"),
        Index("ix_agent_step_conversation", "conversation_id", "id"),
        Index("ix_agent_step_finished_at", "finished_at"),
        Index("ix_agent_step_step_key", "step_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversation.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    node: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    next: Mapped[str | None] = mapped_column(String(32))  # next node, or the end state
    trigger: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    draft: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # Ties model calls and knowledge use made during this step to it (llm_usage,
    # knowledge_use); null for steps logged before it existed.
    step_key: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


# --- Knowledge Entries and Knowledge Proposals (ADR-0002) -----------------------------

KNOWLEDGE_KIND_CHECK = "kind IN ('definition', 'rule', 'example')"
KNOWLEDGE_APPLIES_CHECK = (
    "applies_to IN ('classification', 'extraction', 'resolution', 'reply_interpretation', 'all')"
)
KNOWLEDGE_STEP_CHECK = (
    "step IN ('classification', 'extraction', 'resolution', 'reply_interpretation')"
)


class KnowledgeEntryRow(Base):
    """A Knowledge Entry. Its content exists only here and in its version history."""

    __tablename__ = "knowledge_entry"
    __table_args__ = (
        CheckConstraint(KNOWLEDGE_KIND_CHECK, name="ck_knowledge_entry_kind"),
        CheckConstraint(KNOWLEDGE_APPLIES_CHECK, name="ck_knowledge_entry_applies_to"),
        CheckConstraint("status IN ('active', 'archived')", name="ck_knowledge_entry_status"),
        CheckConstraint("char_length(body) <= 2000", name="ck_knowledge_entry_body_length"),
        Index(
            "ix_knowledge_entry_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index(
            "ix_knowledge_entry_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
        Index("ix_knowledge_entry_status", "status", "applies_to"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    applies_to: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    # Null until the worker has embedded the current version ("not yet searchable").
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMS))
    created_by: Mapped[str] = mapped_column(String(150), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class KnowledgeEntryVersionRow(Base):
    """Every state a Knowledge Entry has had: the database is its only history."""

    __tablename__ = "knowledge_entry_version"
    __table_args__ = (
        CheckConstraint(
            "change IN ('created', 'edited', 'archived', 'restored', 'approved')",
            name="ck_knowledge_entry_version_change",
        ),
        Index("ux_knowledge_entry_version", "entry_id", "version", unique=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    entry_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_entry.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    applies_to: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    change: Mapped[str] = mapped_column(String(16), nullable=False)
    changed_by: Mapped[str] = mapped_column(String(150), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_proposal.id", ondelete="SET NULL")
    )


class KnowledgeProposalRow(Base):
    """A suggested new (entry_id null) or changed Knowledge Entry awaiting approval."""

    __tablename__ = "knowledge_proposal"
    __table_args__ = (
        CheckConstraint(KNOWLEDGE_KIND_CHECK, name="ck_knowledge_proposal_kind"),
        CheckConstraint(KNOWLEDGE_APPLIES_CHECK, name="ck_knowledge_proposal_applies_to"),
        CheckConstraint(
            "status IN ('open', 'approved', 'rejected')", name="ck_knowledge_proposal_status"
        ),
        CheckConstraint(
            "source IN ('person', 'improvement_skill')", name="ck_knowledge_proposal_source"
        ),
        Index("ix_knowledge_proposal_status", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_entry.id", ondelete="CASCADE")
    )
    base_version: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    applies_to: Mapped[str] = mapped_column(String(32), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    source_ref: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )
    created_by: Mapped[str] = mapped_column(String(150), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    decided_by: Mapped[str | None] = mapped_column(String(150))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_reason: Mapped[str | None] = mapped_column(Text)


class KnowledgeUseRow(Base):
    """Which entry versions went into which LLM call (ids only). Deleted with its mail."""

    __tablename__ = "knowledge_use"
    __table_args__ = (
        CheckConstraint(KNOWLEDGE_STEP_CHECK, name="ck_knowledge_use_step"),
        Index("ix_knowledge_use_entry_at", "entry_id", "at"),
        Index("ix_knowledge_use_mail", "inbound_mail_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    inbound_mail_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inbound_mail.id", ondelete="CASCADE"), nullable=False
    )
    # One LLM call: every row of a call shares this id.
    call_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    step: Mapped[str] = mapped_column(String(32), nullable=False)
    entry_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_entry.id", ondelete="CASCADE"), nullable=False
    )
    entry_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # The agent step (agent_step.step_key) the call belonged to; null for classification.
    agent_step_key: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


# --- language-model usage and settings (issue #12) ----------------------------------------

LLM_PURPOSE_CHECK = (
    "purpose IN ('classification', 'extraction', 'resolution_tiebreak', "
    "'reply_interpretation', 'embedding', 'benchmark', 'pseudonymisation')"
)


class LlmUsageRow(Base):
    """One language-model call: tokens and estimated cost, no prompt or response text.

    Kept after its Conversation and Inbound Mail are purged (the links become null): the
    row then holds no personal data."""

    __tablename__ = "llm_usage"
    __table_args__ = (
        CheckConstraint(LLM_PURPOSE_CHECK, name="ck_llm_usage_purpose"),
        CheckConstraint("outcome IN ('ok', 'error')", name="ck_llm_usage_outcome"),
        Index("ix_llm_usage_at", "at"),
        Index("ix_llm_usage_conversation", "conversation_id"),
        Index("ix_llm_usage_mail", "inbound_mail_id"),
        Index("ix_llm_usage_step", "agent_step_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cached_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    estimated_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversation.id", ondelete="SET NULL")
    )
    inbound_mail_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inbound_mail.id", ondelete="SET NULL")
    )
    agent_step_key: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    outcome: Mapped[str] = mapped_column(String(8), nullable=False)


class AppSettingRow(Base):
    """A setting changed in the UI (e.g. the daily language-model budget)."""

    __tablename__ = "app_setting"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(150), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ScalingSampleRow(Base):
    """The Architecture page's scaling history: every 10 s the scheduler records the
    queue depth (None while the queue is unreachable) and how many workers are running.
    No personal data. Rows older than 24 hours are deleted."""

    __tablename__ = "scaling_sample"

    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    queue_depth: Mapped[int | None] = mapped_column(Integer)
    workers: Mapped[int] = mapped_column(Integer, nullable=False)


# --- Feedback Cases and the Benchmark (ADR-0002, checklist A4) ---------------------------

FEEDBACK_STAGE_CHECK = (
    "stage IN ('classification', 'extraction', 'resolution', 'details', "
    "'reply_interpretation', 'other')"
)
FEEDBACK_WHAT_CHECK = (
    "what_wrong IN ('category', 'customer_location', 'order_details', 'asking', "
    "'reply_understanding', 'other')"
)
# alc.domain.feedback.DISMISS_REASON_NAMES: a fixed code, never free text (migration 0015)
FEEDBACK_REASON_CHECK = (
    "status_reason IN ('duplicate', 'not_a_mistake', 'cannot_be_fixed', 'out_of_scope', "
    "'test_mail', 'other')"
)


class FeedbackCaseRow(Base):
    """An Inbound Mail a person marked as wrongly handled, pseudonymised.

    Exempt from the retention purge: the purge deletes the source mail and Conversation
    and the soft references below become NULL (ON DELETE SET NULL); nothing else of the
    case changes. `pending_expected` / `pending_note` hold the person's raw input only
    until the worker has pseudonymised the case (minutes), then they are cleared.
    """

    __tablename__ = "feedback_case"
    __table_args__ = (
        CheckConstraint(FEEDBACK_STAGE_CHECK, name="ck_feedback_case_stage"),
        CheckConstraint(FEEDBACK_WHAT_CHECK, name="ck_feedback_case_what_wrong"),
        CheckConstraint(
            "status IN ('open', 'addressed', 'dismissed')", name="ck_feedback_case_status"
        ),
        CheckConstraint(
            "pseudonymisation IN ('pending', 'done', 'blocked')",
            name="ck_feedback_case_pseudonymisation",
        ),
        CheckConstraint("char_length(note) <= 4000", name="ck_feedback_case_note_length"),
        CheckConstraint(FEEDBACK_REASON_CHECK, name="ck_feedback_case_status_reason"),
        Index("ix_feedback_case_status", "status", "created_at"),
        Index("ix_feedback_case_pseudonymisation", "pseudonymisation", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_by: Mapped[str] = mapped_column(String(150), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    what_wrong: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )
    status_reason: Mapped[str | None] = mapped_column(Text)
    status_changed_by: Mapped[str | None] = mapped_column(String(150))
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Soft references to the originals; NULL once retention has purged them.
    inbound_mail_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inbound_mail.id", ondelete="SET NULL")
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversation.id", ondelete="SET NULL")
    )
    pseudonymisation: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    pseudonymisation_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    blocked_reason: Mapped[str | None] = mapped_column(String(64))
    replaced_count: Mapped[int | None] = mapped_column(Integer)
    pending_expected: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    pending_note: Mapped[str | None] = mapped_column(Text)
    pseudonymised_input: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    actual_output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    expected_output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)
    knowledge_used: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    addressed_by_run: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("benchmark_run.id", ondelete="SET NULL")
    )


class BenchmarkRunRow(Base):
    """One Benchmark run: every open and addressed Feedback Case replayed and scored."""

    __tablename__ = "benchmark_run"
    __table_args__ = (
        CheckConstraint(
            "state IN ('queued', 'running', 'finished', 'stopped', 'failed')",
            name="ck_benchmark_run_state",
        ),
        CheckConstraint("trigger IN ('ui', 'skill', 'cli')", name="ck_benchmark_run_trigger"),
        CheckConstraint("mode IN ('in_cluster', 'external')", name="ck_benchmark_run_mode"),
        Index("ix_benchmark_run_created_at", "created_at"),
        Index("ix_benchmark_run_state", "state"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    requested_by: Mapped[str] = mapped_column(String(150), nullable=False)
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    # in_cluster: replayed by the worker or the CLI in a pod; external: replayed on a
    # developer machine (working-copy prompts) and posted through the skill API.
    mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="in_cluster", server_default="in_cluster"
    )
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="queued", server_default="queued"
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The current claim of a running run: only that worker writes to it (migration 0015).
    claim_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Claims that did not end cleanly (a hand-back on shutdown gives its attempt back).
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    # Open Knowledge Proposals treated as active (what-if); empty for a plain run.
    proposal_ids: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # Active entry ids and versions at the start, and the proposals included.
    knowledge_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    totals: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    progress_done: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    progress_total: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # Estimated cost of the run's model calls (llm_usage, purpose 'benchmark', while it
    # ran); None for a run replayed outside the cluster (not recorded here).
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    error: Mapped[str | None] = mapped_column(String(120))


class BenchmarkResultRow(Base):
    __tablename__ = "benchmark_result"
    __table_args__ = (
        Index("ux_benchmark_result_run_case", "run_id", "case_id", unique=True),
        Index("ix_benchmark_result_case", "case_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("benchmark_run.id", ondelete="CASCADE"), nullable=False
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("feedback_case.id", ondelete="CASCADE"), nullable=False
    )
    # None: the replay failed (e.g. the provider was unavailable); not scored.
    passed: Mapped[bool | None] = mapped_column(Boolean)
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )


class ConversationCandidateRow(Base):
    """A Customer and Location the agent saw for a Conversation (search results and
    looked-up Locations), so a person can name the right one in a Feedback Case. Ids
    only; deleted with the Conversation."""

    __tablename__ = "conversation_candidate"
    __table_args__ = (
        Index(
            "ux_conversation_candidate",
            "conversation_id",
            "customer_number",
            "location_id",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversation.id", ondelete="CASCADE"), nullable=False
    )
    customer_number: Mapped[str] = mapped_column(String(64), nullable=False)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False)
    score: Mapped[float | None] = mapped_column(Float)
    seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
