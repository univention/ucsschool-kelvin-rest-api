# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from sqlalchemy import delete, insert, select, text

from ucsschool_objects.core.adapters.sqlalchemy.upsert import dialect_insert
from ucsschool_objects.database_models import PendingGroupMember

if TYPE_CHECKING:
    from collections.abc import Collection
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

_MEMBER_LOCK_CLASS = 0x6B656C76
# Members share a bounded set of locks, so that a group with thousands of
# members can't fill PostgreSQL's lock table (max_locks_per_transaction).
_MEMBER_LOCK_SLOTS = 1024


def _lock_slot(member: str) -> int:
    digest = hashlib.blake2b(member.encode(), digest_size=8).digest()
    return int.from_bytes(digest) % _MEMBER_LOCK_SLOTS


class SQLAlchemyPendingGroupMembers:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def replace(self, group_public_id: UUID, member_dns: Collection[str]) -> None:
        _ = await self._session.execute(
            delete(PendingGroupMember).where(PendingGroupMember.group_public_id == group_public_id)
        )
        if member_dns:
            _ = await self._session.execute(
                insert(PendingGroupMember),
                [
                    {"group_public_id": group_public_id, "member_dn": dn}
                    for dn in dict.fromkeys(member_dns)
                ],
            )

    async def members_waiting_in(self, group_public_id: UUID) -> set[str]:
        result = await self._session.execute(
            select(PendingGroupMember.member_dn).where(
                PendingGroupMember.group_public_id == group_public_id
            )
        )
        return set(result.scalars())

    async def groups_waiting_for(self, member_dn: str) -> set[UUID]:
        result = await self._session.execute(
            select(PendingGroupMember.group_public_id).where(PendingGroupMember.member_dn == member_dn)
        )
        return set(result.scalars())

    async def add(self, member_dn: str, group_public_ids: Collection[UUID]) -> None:
        if not group_public_ids:
            return
        _ = await self._session.execute(
            dialect_insert(
                self._session.get_bind().dialect.name, PendingGroupMember
            ).on_conflict_do_nothing(),
            [{"group_public_id": group_id, "member_dn": member_dn} for group_id in group_public_ids],
        )

    async def remove(self, member_dn: str, group_public_ids: Collection[UUID]) -> None:
        _ = await self._session.execute(
            delete(PendingGroupMember).where(
                PendingGroupMember.member_dn == member_dn,
                PendingGroupMember.group_public_id.in_(group_public_ids),
            )
        )

    async def lock(self, members: Collection[str]) -> None:
        # SQLite runs one writing transaction at a time.
        if not members or self._session.get_bind().dialect.name != "postgresql":
            return
        # Taking the locks in one order keeps two transactions from waiting for each other.
        slots = sorted({_lock_slot(member) for member in members})
        _ = await self._session.execute(
            text(
                "SELECT pg_advisory_xact_lock(:lock_class, slot) "
                + "FROM unnest(CAST(:slots AS integer[])) AS slot"
            ),
            {"lock_class": _MEMBER_LOCK_CLASS, "slots": slots},
        )
