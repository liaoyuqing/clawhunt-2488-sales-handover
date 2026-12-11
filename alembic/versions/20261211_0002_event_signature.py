"""add the event signature fingerprint for durable replay protection

Revision ID: 20261211_0002
Revises: 20261210_0001
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261211_0002"
down_revision = "20261210_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The signature of the request that produced the inbox row. Storing it makes
    # replay detection survive a restart: the in-process cache is only a fast path.
    op.add_column(
        "sales_handover_events",
        sa.Column("signature", sa.String(length=64), nullable=True),
    )
    op.create_unique_constraint(
        "uq_sales_handover_events_signature",
        "sales_handover_events",
        ["signature"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_sales_handover_events_signature",
        "sales_handover_events",
        type_="unique",
    )
    op.drop_column("sales_handover_events", "signature")
