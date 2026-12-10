"""sales_handovers, event inbox and notification ledger

Revision ID: 20261210_0001
Revises:
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261210_0001"
down_revision = None
branch_labels = None
depends_on = None

STATUSES = ("pending_claim", "returned_for_info", "claimed", "cancelled")
CRM_STATUSES = ("pending", "synced", "failed")


def _status_check() -> str:
    values = ", ".join(f"'{item}'" for item in STATUSES)
    return f"status IN ({values})"


def _crm_check() -> str:
    values = ", ".join(f"'{item}'" for item in CRM_STATUSES)
    return f"crm_sync_status IN ({values})"


def upgrade() -> None:
    op.create_table(
        "sales_handovers",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("contract_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sales_rep_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending_claim'"),
        ),
        sa.Column(
            "package",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "missing_fields",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("intake", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "target_member_manager_id", postgresql.UUID(as_uuid=True), nullable=True
        ),
        sa.Column("claimed_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("return_reason", sa.Text(), nullable=True),
        sa.Column("returned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_event_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "crm_sync_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("crm_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("crm_sync_error", sa.Text(), nullable=True),
        sa.UniqueConstraint("contract_id", name="uq_sales_handovers_contract_id"),
        sa.CheckConstraint(_status_check(), name="ck_sales_handovers_status"),
        sa.CheckConstraint(_crm_check(), name="ck_sales_handovers_crm_sync_status"),
        sa.CheckConstraint(
            "status <> 'claimed' OR claimed_by IS NOT NULL",
            name="ck_sales_handovers_claimed_requires_actor",
        ),
    )
    op.create_index(
        "ix_sales_handovers_org_status", "sales_handovers", ["org_id", "status"]
    )
    op.create_index(
        "ix_sales_handovers_site_status", "sales_handovers", ["site_id", "status"]
    )
    op.create_index(
        "ix_sales_handovers_sales_rep", "sales_handovers", ["sales_rep_id"]
    )

    op.create_table(
        "sales_handover_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("contract_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("handover_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.UniqueConstraint("event_id", name="uq_sales_handover_events_event_id"),
    )
    op.create_index(
        "ix_sales_handover_events_contract", "sales_handover_events", ["contract_id"]
    )

    op.create_table(
        "sales_handover_notifications",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("handover_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("audience", sa.String(length=32), nullable=False),
        sa.Column("template", sa.String(length=64), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "channel",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'stub'"),
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'stubbed'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_sales_handover_notifications_handover",
        "sales_handover_notifications",
        ["handover_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_sales_handover_notifications_handover",
        table_name="sales_handover_notifications",
    )
    op.drop_table("sales_handover_notifications")
    op.drop_index(
        "ix_sales_handover_events_contract", table_name="sales_handover_events"
    )
    op.drop_table("sales_handover_events")
    op.drop_index(
        "ix_sales_handovers_sales_rep", table_name="sales_handovers"
    )
    op.drop_index(
        "ix_sales_handovers_site_status", table_name="sales_handovers"
    )
    op.drop_index("ix_sales_handovers_org_status", table_name="sales_handovers")
    op.drop_table("sales_handovers")

