# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import false, or_, select, true, update

from ucsschool_objects.core.adapters.sqlalchemy.upsert import dialect_insert
from ucsschool_objects.core.domain.entry_csn import (
    UNKNOWN_ENTRY_CSN,
    tombstone_csn,
    validate_entry_csn,
)
from ucsschool_objects.core.domain.ports.object_versions import ObjectVersion
from ucsschool_objects.database_models import ObjectVersion as ObjectVersionModel

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.dml import ReturningInsert


def _claim_upsert(
    dialect_name: str, public_id: UUID, entry_csn: str, *, create: bool, direct: bool
) -> ReturningInsert[UUID]:
    """Insert the version, or raise the stored one if ``entry_csn`` is newer.

    The statement returns a row only if it wrote one. On conflict PostgreSQL
    locks the stored row even when the WHERE clause rejects the update, which
    serialises concurrent writers of the same object.
    """
    stmt = dialect_insert(dialect_name, ObjectVersionModel).values(
        public_id=public_id,
        entry_csn=entry_csn,
        deleted=False,
        event_csn=None if direct else entry_csn,
    )
    stored = ObjectVersionModel.__table__.c
    newer = stored.entry_csn < stmt.excluded.entry_csn
    return stmt.on_conflict_do_update(
        index_elements=[ObjectVersionModel.public_id],
        set_={"entry_csn": stmt.excluded.entry_csn, "deleted": false()},
        where=newer if create else newer & (stored.deleted == false()),
    ).returning(ObjectVersionModel.public_id)


def _tombstone_upsert(dialect_name: str, public_id: UUID, csn: str) -> ReturningInsert[UUID]:
    stmt = dialect_insert(dialect_name, ObjectVersionModel).values(
        public_id=public_id, entry_csn=csn, deleted=True, event_csn=csn
    )
    stored = ObjectVersionModel.__table__.c
    return stmt.on_conflict_do_update(
        index_elements=[ObjectVersionModel.public_id],
        set_={
            "entry_csn": stmt.excluded.entry_csn,
            "deleted": true(),
            "event_csn": stmt.excluded.event_csn,
        },
        where=or_(stored.event_csn.is_(None), stored.event_csn < stmt.excluded.event_csn),
    ).returning(ObjectVersionModel.public_id)


class SQLAlchemyObjectVersions:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @property
    def _dialect_name(self) -> str:
        return self._session.get_bind().dialect.name

    async def claim(
        self, public_id: UUID, entry_csn: str, *, create: bool = False, direct: bool = False
    ) -> bool:
        _ = validate_entry_csn(entry_csn)
        if not direct:
            _ = await self._session.execute(
                update(ObjectVersionModel)
                .where(
                    ObjectVersionModel.public_id == public_id,
                    or_(
                        ObjectVersionModel.event_csn.is_(None),
                        ObjectVersionModel.event_csn < entry_csn,
                    ),
                )
                .values(event_csn=entry_csn)
            )
        stmt = _claim_upsert(self._dialect_name, public_id, entry_csn, create=create, direct=direct)
        return (await self._session.execute(stmt)).first() is not None

    async def tombstone(self, public_id: UUID, last_entry_csn: str) -> bool:
        stmt = _tombstone_upsert(self._dialect_name, public_id, tombstone_csn(last_entry_csn))
        return (await self._session.execute(stmt)).first() is not None

    async def mark_deleted(self, public_id: UUID) -> None:
        stmt = dialect_insert(self._dialect_name, ObjectVersionModel).values(
            public_id=public_id,
            entry_csn=UNKNOWN_ENTRY_CSN,
            deleted=True,
        )
        _ = await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=[ObjectVersionModel.public_id], set_={"deleted": true()}
            )
        )

    async def get(self, public_id: UUID) -> ObjectVersion | None:
        row = (
            await self._session.execute(
                select(ObjectVersionModel).where(ObjectVersionModel.public_id == public_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return ObjectVersion(
            public_id=row.public_id,
            entry_csn=row.entry_csn,
            deleted=row.deleted,
            event_csn=row.event_csn,
        )
