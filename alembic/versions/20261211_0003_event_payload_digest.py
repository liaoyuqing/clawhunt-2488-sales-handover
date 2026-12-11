"""store a digest instead of the raw event payload

Revision ID: 20261211_0003
Revises: 20261211_0002
Create Date: 2026-12-11

The inbox row used to keep ``payload`` verbatim. An event can carry a bottom
price or a concession rate, and an audit table is exactly where such a value
would outlive the request-level redaction, so the table now keeps:

* ``payload_sha256`` — a digest of the bytes that were consumed, which proves
  identity without keeping the content;
* ``payload`` — the same structure with every commercial term already removed
  (keys dropped, phrases replaced by the placeholder);
* ``redacted_fields`` — the paths that the redaction removed.

Existing rows keep their payload: it was written before this rule existed and
truncating history would destroy the audit trail. New rows never carry a term.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261211_0003"
down_revision = "20261211_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sales_handover_events",
        sa.Column("payload_sha256", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "sales_handover_events",
        sa.Column(
            "redacted_fields",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("sales_handover_events", "redacted_fields")
    op.drop_column("sales_handover_events", "payload_sha256")
