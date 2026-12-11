"""ORM model for the signed-contract handover and its audit children."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Dialect-adaptive types: PostgreSQL keeps JSONB and UUID, while SQLite (used by
# the zero-dependency offline check) falls back to JSON and CHAR(32). The Alembic
# migration is written for PostgreSQL and is not affected by this choice.
JSONType = JSON().with_variant(JSONB, "postgresql")
UUIDType = Uuid(as_uuid=True)

from .constants import (
    ALL_CRM_STATUSES,
    ALL_STATUSES,
    CRM_PENDING,
    STATUS_PENDING_CLAIM,
)


class Base(DeclarativeBase):
    """Declarative base shared by the models and Alembic."""


class OrgScopedMixin:
    """Columns every business table in this workspace carries."""

    org_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def _identifier_in(values: tuple[str, ...]) -> str:
    """Render an ``IN`` list from code constants, refusing anything else.

    The status names are compiled into the schema, never taken from input, and
    each one is checked against ``[a-z_]+`` before it is quoted. The generated
    DDL therefore cannot carry a quote, a space or a statement, whatever future
    edits do to the constant tuples.
    """

    for value in values:
        if re.fullmatch(r"[a-z_]+", value) is None:
            raise ValueError(f"not a status identifier: {value!r}")
    return " IN (" + ", ".join(f"'{value}'" for value in values) + ")"


class SalesHandover(OrgScopedMixin, Base):
    """One row per signed contract; ``contract_id`` is unique."""

    __tablename__ = "sales_handovers"
    __table_args__ = (
        UniqueConstraint("contract_id", name="uq_sales_handovers_contract_id"),
        CheckConstraint("status" + _identifier_in(ALL_STATUSES), name="ck_sales_handovers_status"),
        CheckConstraint(
            "crm_sync_status" + _identifier_in(ALL_CRM_STATUSES),
            name="ck_sales_handovers_crm_sync_status",
        ),
        CheckConstraint(
            "status <> 'claimed' OR claimed_by IS NOT NULL",
            name="ck_sales_handovers_claimed_requires_actor",
        ),
        Index("ix_sales_handovers_org_status", "org_id", "status"),
        Index("ix_sales_handovers_site_status", "site_id", "status"),
        Index("ix_sales_handovers_sales_rep", "sales_rep_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, primary_key=True, default=uuid.uuid4
    )
    contract_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    lead_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    sales_rep_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=STATUS_PENDING_CLAIM
    )
    package: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, server_default="{}"
    )
    missing_fields: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, server_default="[]"
    )
    intake: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    target_member_manager_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, nullable=True
    )
    claimed_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    return_reason: Mapped[str | None] = mapped_column(Text)
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_event_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    crm_sync_status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=CRM_PENDING
    )
    crm_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    crm_sync_error: Mapped[str | None] = mapped_column(Text)

    @property
    def is_complete(self) -> bool:
        """A handover counts as handed over only once a member manager claims it."""

        return self.status == "claimed"


class HandoverEvent(Base):
    """Inbox of consumed events, unique per ``event_id`` (second idempotency layer)."""

    __tablename__ = "sales_handover_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_sales_handover_events_event_id"),
        UniqueConstraint("signature", name="uq_sales_handover_events_signature"),
        Index("ix_sales_handover_events_contract", "contract_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    contract_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    handover_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    # Durable replay protection: the HMAC signature of the request that produced
    # this row. It survives a restart, so a captured request cannot be replayed
    # after the process comes back, and the in-process cache is only a fast path.
    signature: Mapped[str | None] = mapped_column(String(64))
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # The raw payload is NOT stored: it can carry a bottom price or a
    # concession rate, and an audit table is exactly where such a leak would
    # survive a request that was otherwise redacted. The digest proves which
    # event arrived; the redacted copy keeps the replay-relevant shape.
    payload_sha256: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, server_default="{}"
    )
    redacted_fields: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, server_default="[]"
    )


class HandoverNotification(Base):
    """Stub outbound notification ledger (advisor / member-manager group)."""

    __tablename__ = "sales_handover_notifications"
    __table_args__ = (
        Index("ix_sales_handover_notifications_handover", "handover_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    handover_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    audience: Mapped[str] = mapped_column(String(32), nullable=False)
    template: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, server_default="{}"
    )
    channel: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="stub"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="stubbed"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
