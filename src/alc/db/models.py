"""SQLAlchemy models. Schema changes go through Alembic (src/alc/db/migrations).

Everything the migrations create (indexes, CHECK constraints) is declared here too, so
`alembic check` / autogenerate stays clean (tests/integration/test_schema.py).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    Identity,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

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
        Index(
            "ix_inbound_mail_unclassified",
            "received_at",
            postgresql_where=text("category IS NULL"),
        ),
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
