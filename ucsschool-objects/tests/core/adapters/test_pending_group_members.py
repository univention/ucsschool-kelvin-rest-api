# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import delete
from sqlalchemy.dialects import postgresql
from ucsschool_objects.core.adapters.sqlalchemy import SQLAlchemyPendingGroupMembers
from ucsschool_objects.core.adapters.sqlalchemy.pending_group_members import _lock_slot
from ucsschool_objects.database_models import Group as GroupModel

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

DN_1 = "uid=student1,cn=schueler,cn=users,ou=school1,dc=test"
DN_2 = "uid=student2,cn=schueler,cn=users,ou=school1,dc=test"


@pytest.fixture(params=["db_session", "postgres_db_session"])
def session(request: pytest.FixtureRequest) -> AsyncSession:
    return cast("AsyncSession", request.getfixturevalue(request.param))


@pytest.fixture
def pending(session: AsyncSession) -> SQLAlchemyPendingGroupMembers:
    return SQLAlchemyPendingGroupMembers(session)


async def _group(group_factory: Any, session: AsyncSession) -> uuid.UUID:
    group = await group_factory(db_session=session)
    return cast(uuid.UUID, group.public_id)


async def test_replace_stores_the_waiting_members(
    pending: SQLAlchemyPendingGroupMembers, session: AsyncSession, group_factory: Any
) -> None:
    group = await _group(group_factory, session)

    await pending.replace(group, [DN_1, DN_2, DN_1])

    assert await pending.groups_waiting_for(DN_1) == {group}
    assert await pending.groups_waiting_for(DN_2) == {group}


async def test_replace_drops_the_members_stored_before(
    pending: SQLAlchemyPendingGroupMembers, session: AsyncSession, group_factory: Any
) -> None:
    group = await _group(group_factory, session)
    await pending.replace(group, [DN_1])

    await pending.replace(group, [DN_2])
    assert await pending.groups_waiting_for(DN_1) == set()
    assert await pending.groups_waiting_for(DN_2) == {group}

    await pending.replace(group, [])
    assert await pending.groups_waiting_for(DN_2) == set()


async def test_replace_leaves_other_groups_alone(
    pending: SQLAlchemyPendingGroupMembers, session: AsyncSession, group_factory: Any
) -> None:
    group, other = await _group(group_factory, session), await _group(group_factory, session)
    await pending.replace(group, [DN_1])
    await pending.replace(other, [DN_1])

    await pending.replace(group, [])

    assert await pending.groups_waiting_for(DN_1) == {other}


async def test_remove_forgets_the_member_only_in_the_given_groups(
    pending: SQLAlchemyPendingGroupMembers, session: AsyncSession, group_factory: Any
) -> None:
    group, other = await _group(group_factory, session), await _group(group_factory, session)
    await pending.replace(group, [DN_1, DN_2])
    await pending.replace(other, [DN_1])

    await pending.remove(DN_1, [group])
    await pending.remove(DN_1, [])

    assert await pending.groups_waiting_for(DN_1) == {other}
    assert await pending.groups_waiting_for(DN_2) == {group}


async def test_add_keeps_the_other_waiting_members(
    pending: SQLAlchemyPendingGroupMembers, session: AsyncSession, group_factory: Any
) -> None:
    group, other = await _group(group_factory, session), await _group(group_factory, session)
    await pending.replace(group, [DN_2])

    await pending.add(DN_1, [group, other])
    await pending.add(DN_1, [group])
    await pending.add(DN_1, [])

    assert await pending.groups_waiting_for(DN_1) == {group, other}
    assert await pending.groups_waiting_for(DN_2) == {group}


async def test_deleting_the_group_deletes_its_waiting_members(
    pending: SQLAlchemyPendingGroupMembers, session: AsyncSession, group_factory: Any
) -> None:
    group = await _group(group_factory, session)
    await pending.replace(group, [DN_1])

    _ = await session.execute(delete(GroupModel).where(GroupModel.public_id == group))

    assert await pending.groups_waiting_for(DN_1) == set()


async def test_members_waiting_in_returns_the_group_s_waiting_members(
    pending: SQLAlchemyPendingGroupMembers, session: AsyncSession, group_factory: Any
) -> None:
    group, other = await _group(group_factory, session), await _group(group_factory, session)
    await pending.replace(group, [DN_1, DN_2])
    await pending.replace(other, [DN_1])

    assert await pending.members_waiting_in(group) == {DN_1, DN_2}
    assert await pending.members_waiting_in(other) == {DN_1}


async def test_lock_returns_while_no_other_transaction_holds_the_members(
    pending: SQLAlchemyPendingGroupMembers,
) -> None:
    await pending.lock([])
    await pending.lock([DN_1, DN_2])
    await pending.lock([DN_1])


async def test_lock_takes_the_slots_of_all_members_in_one_order() -> None:
    session = MagicMock()
    session.get_bind.return_value.dialect = postgresql.dialect()
    session.execute = AsyncMock()
    pending = SQLAlchemyPendingGroupMembers(session)

    await pending.lock([DN_1, DN_2])
    await pending.lock([DN_2, DN_1, DN_2])

    first, second = (call.args for call in session.execute.await_args_list)
    assert "pg_advisory_xact_lock" in str(first[0])
    assert first[1] == second[1]
    assert first[1]["slots"] == sorted({_lock_slot(DN_1), _lock_slot(DN_2)})


# Locks need separate connections, so these tests run against PostgreSQL only.


async def _lock_in_new_session(engine: AsyncEngine, members: list[str]) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    async with AsyncSession(engine) as session, session.begin():
        await SQLAlchemyPendingGroupMembers(session).lock(members)


async def test_lock_waits_for_the_transaction_holding_one_of_the_members(
    postgres_db_engine: AsyncEngine,
) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    async with AsyncSession(postgres_db_engine) as session, session.begin():
        await SQLAlchemyPendingGroupMembers(session).lock([DN_1, DN_2])
        second = asyncio.create_task(_lock_in_new_session(postgres_db_engine, [DN_2, "other"]))
        await asyncio.sleep(0.3)
        assert not second.done(), "the second transaction was not blocked by the first one's lock"

    await asyncio.wait_for(second, timeout=5)


async def test_lock_of_other_members_does_not_wait(postgres_db_engine: AsyncEngine) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    assert _lock_slot(DN_1) != _lock_slot(DN_2)
    async with AsyncSession(postgres_db_engine) as session, session.begin():
        await SQLAlchemyPendingGroupMembers(session).lock([DN_1])
        await asyncio.wait_for(_lock_in_new_session(postgres_db_engine, [DN_2]), timeout=5)
