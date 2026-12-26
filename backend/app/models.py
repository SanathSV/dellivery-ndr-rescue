"""ORM models: the Phase 1 subset of PRODUCT_FEATURES.md section 6.

Notes on deliberate choices:
- `ndrs` uses a surrogate `id` plus UNIQUE(tms_key_id, ndr_id). Every TMS key is
  its own tenant, so the same ndr_id under two keys must not collide.
- `jobs` has UNIQUE(tms_key_id, idempotency_key): one write job per key per
  tenant, enforced by the database, not just by code.
- `tms_keys.fingerprint` (sha256 of the secret) finds an existing key without
  comparing secrets; the secret itself is never logged.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _now_col() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class TmsKey(Base):
    __tablename__ = "tms_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # own | eval | fake
    secret: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    label: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = _now_col()

    def __repr__(self) -> str:  # never print the secret
        return f"TmsKey(id={self.id}, kind={self.kind!r}, label={self.label!r})"


class Ndr(Base):
    __tablename__ = "ndrs"
    __table_args__ = (
        UniqueConstraint("tms_key_id", "ndr_id", name="uq_ndrs_key_ndr"),
        Index("ix_ndrs_key_awb", "tms_key_id", "awb"),
        Index("ix_ndrs_phone", "phone"),
        Index("ix_ndrs_key_seen", "tms_key_id", "last_seen_open_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tms_key_id: Mapped[int] = mapped_column(ForeignKey("tms_keys.id"), nullable=False)
    ndr_id: Mapped[str] = mapped_column(String(64), nullable=False)
    awb: Mapped[str] = mapped_column(String(64), nullable=False)
    brand: Mapped[str | None] = mapped_column(String(100))
    reason_code: Mapped[str] = mapped_column(String(40), nullable=False)
    courier_remark: Mapped[str | None] = mapped_column(Text)
    attempt_no: Mapped[int | None] = mapped_column(SmallInteger)
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cod_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    payment_mode: Mapped[str | None] = mapped_column(String(20))
    customer_name: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(20))
    preferred_language: Mapped[str | None] = mapped_column(String(10))
    line1: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(String(100))
    pincode: Mapped[str | None] = mapped_column(String(10))
    items: Mapped[list[Any] | None] = mapped_column(JSONB)
    raw: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ingested_at: Mapped[datetime] = _now_col()
    # Feed reader (Phase 3): first seen after the first full read (goes first, INT-03); the last time
    # it was in the open feed (an NDR the feed no longer lists is closed: the pacer skips it).
    new_arrival: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    last_seen_open_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_ndr", "ndr_pk"),
        Index("ix_conversations_state", "state"),
        Index("ix_conversations_silence", "silence_deadline", postgresql_where=text("silence_deadline IS NOT NULL")),
        Index("ix_conversations_activity", "last_activity_at"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    ndr_pk: Mapped[int] = mapped_column(ForeignKey("ndrs.id"), nullable=False)
    tms_key_id: Mapped[int] = mapped_column(ForeignKey("tms_keys.id"), nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)  # eval | http | test | pacer | web
    is_eval: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    language: Mapped[str] = mapped_column(String(10), nullable=False)  # en | hi | hinglish | ta
    script: Mapped[str] = mapped_column(String(12), nullable=False)  # latin | devanagari | tamil
    # active -> awaiting_confirm -> writing -> booked | returned | opted_out | desk | handoff_pending | closed
    state: Mapped[str] = mapped_column(String(20), nullable=False, server_default=text("'active'"))
    staged_action: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    booking: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    mask_map: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    outcome: Mapped[str | None] = mapped_column(String(30))
    desk_reason: Mapped[str | None] = mapped_column(String(60))
    # Test mode only: the conversation's pinned "now" (IST). NULL means real time.
    clock_override: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now_col()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Silence timer (TIME-01, Phase 3): when it acts next, and what it does then (waiting: the
    # reminder; reminded: the no-reply step). NULL while the bot isn't waiting for the customer.
    silence_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    silence_stage: Mapped[str | None] = mapped_column(String(10))
    reminders_sent: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("0"))
    # Desk (Phase 4, OPS-04/05): the agent who claimed it, the agent who took it over (the bot is paused
    # while set), and when anything last happened (the console's live list is sorted by it).
    claimed_by: Mapped[str | None] = mapped_column(String(80))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    taken_over_by: Mapped[str | None] = mapped_column(String(80))
    taken_over_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_activity_at: Mapped[datetime] = _now_col()


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (Index("ix_messages_conversation", "conversation_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), nullable=False)
    direction: Mapped[str] = mapped_column(String(3), nullable=False)  # in | out
    sender: Mapped[str] = mapped_column(String(10), nullable=False)  # customer | bot | agent
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # What the model may see of this message: customer text masked ([PIN1], [DATE1] ...),
    # the customer's name as [NAME]. Saved so a reloaded history is exactly what the model saw.
    safe_text: Mapped[str | None] = mapped_column(Text)
    template_id: Mapped[str | None] = mapped_column(String(80))
    author: Mapped[str | None] = mapped_column(String(80))  # the agent's name when sender = agent (Phase 4)
    created_at: Mapped[datetime] = _now_col()


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index(
            "uq_jobs_key_idempotency",
            "tms_key_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index("ix_jobs_pick", "tms_key_id", "status", "priority", "due_at"),
        Index("ix_jobs_ndr", "ndr_pk"),
        Index("ix_jobs_depends_on", "depends_on"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tms_key_id: Mapped[int] = mapped_column(ForeignKey("tms_keys.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # write | verify
    action: Mapped[str] = mapped_column(String(20), nullable=False)  # reattempt | opt-out | ...
    ndr_pk: Mapped[int | None] = mapped_column(ForeignKey("ndrs.id"))
    awb: Mapped[str] = mapped_column(String(64), nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    idempotency_key: Mapped[str | None] = mapped_column(String(120))
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False)  # 0 = highest
    due_at: Mapped[datetime] = _now_col()
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    # queued | sending | verifying | done | failed | cancelled
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default=text("'queued'"))
    # Runs only after this job has finished (any outcome). Used so an NDR's opt-out
    # waits for its confirmed booking (decision A, 23 Dec 2026).
    depends_on: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", name="fk_jobs_depends_on"))
    last_error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _now_col()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class OptOut(Base):
    """A phone that said STOP, within the TMS tenant (key) it was said on (R5).

    Per tenant, not global: every NDR made with `POST /v1/sandbox/ndr` has the same phone, so a
    global list let one judge's STOP silence another judge's tenant, and our tests silence theirs.
    """
    __tablename__ = "opt_outs"

    tms_key_id: Mapped[int] = mapped_column(ForeignKey("tms_keys.id"), primary_key=True)
    phone: Mapped[str] = mapped_column(String(20), primary_key=True)
    at: Mapped[datetime] = _now_col()
    source: Mapped[str] = mapped_column(String(40), nullable=False)


class Event(Base):
    """Append-only timeline (WB-02). Rows are never updated or deleted."""

    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_ndr_at", "ndr_pk", "at"),
        Index("ix_events_conversation_at", "conversation_id", "at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = _now_col()
    ndr_pk: Mapped[int | None] = mapped_column(ForeignKey("ndrs.id"))
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"))
    actor: Mapped[str] = mapped_column(String(60), nullable=False)
    type: Mapped[str] = mapped_column(String(60), nullable=False)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class Cost(Base):
    __tablename__ = "costs"
    __table_args__ = (Index("ix_costs_conversation", "conversation_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"))
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # model | channel | voice
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    amount_inr: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    at: Mapped[datetime] = _now_col()


class Brand(Base):
    """Per-brand rules the desk can change (PHASE_04 D15, BRAND-01 in part). No row = the defaults."""

    __tablename__ = "brands"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    high_value_threshold: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))  # NULL = HIGH_VALUE_THRESHOLD
    prepaid_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # 26 Dec: false = no high-value check for this brand (the bot handles every amount)
    high_value_check: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    updated_by: Mapped[str | None] = mapped_column(String(80))
    updated_at: Mapped[datetime] = _now_col()


class Setting(Base):
    """Settings the desk can change (26 Dec). One row per setting; no row = the value from .env.
    The first: "quiet_hours" {"enabled", "start", "end"} (`app.desk.quiet_hours`)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(80))
    updated_at: Mapped[datetime] = _now_col()


__all__ = [
    "Base",
    "Brand",
    "Conversation",
    "Cost",
    "Event",
    "Job",
    "Message",
    "Ndr",
    "OptOut",
    "Setting",
    "TmsKey",
]
