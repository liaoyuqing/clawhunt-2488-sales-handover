"""Portable ``INSERT ... ON CONFLICT DO NOTHING`` for the supported dialects.

The production database is PostgreSQL 16, where ``postgresql.insert`` is the
natural choice. The offline self-check runs the same service code on SQLite, so
the statement is built from whichever dialect the session is bound to, and the
primary key is generated in Python instead of relying on a server default.
"""

from __future__ import annotations

import uuid
from typing import Any, Sequence

from sqlalchemy.orm import Session


def insert_ignore(
    session: Session,
    model: Any,
    values: dict[str, Any],
    conflict_on: Sequence[str],
) -> Any | None:
    """Insert one row, ignoring a conflict on ``conflict_on``.

    Returns the new primary key, or ``None`` when the row already existed.
    """

    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    else:  # pragma: no cover - defensive
        raise RuntimeError(f"unsupported dialect for upsert: {dialect}")

    row = dict(values)
    row.setdefault("id", uuid.uuid4())
    stmt = (
        dialect_insert(model)
        .values(**row)
        .on_conflict_do_nothing(index_elements=list(conflict_on))
        .returning(model.id)
    )
    # RETURNING is used because psycopg reports rowcount -1 for an
    # INSERT ... ON CONFLICT statement, while the returned id is unambiguous:
    # a value means this call created the row, None means it already existed.
    return session.execute(stmt).scalar_one_or_none()
