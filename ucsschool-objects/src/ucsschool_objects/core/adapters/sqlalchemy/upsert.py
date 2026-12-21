# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

if TYPE_CHECKING:
    from sqlalchemy.dialects.postgresql.dml import Insert as PostgreSQLInsert
    from sqlalchemy.dialects.sqlite.dml import Insert as SQLiteInsert

    from ucsschool_objects.database_models import Base


def dialect_insert(dialect_name: str, model: type[Base]) -> PostgreSQLInsert | SQLiteInsert:
    """An INSERT of the dialect's own construct: only those support ON CONFLICT."""
    if dialect_name == "postgresql":
        return postgresql_insert(model)
    return sqlite_insert(model)
