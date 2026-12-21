# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, cast

import pytest
from pytest import FixtureRequest
from sqlalchemy import delete
from sqlalchemy.dialects import postgresql, sqlite
from ucsschool_objects import InvalidEntryCSN, ObjectVersion
from ucsschool_objects.core.adapters.sqlalchemy import SQLAlchemyObjectVersions
from ucsschool_objects.core.adapters.sqlalchemy.object_versions import (
    _claim_upsert,
    _tombstone_upsert,
)
from ucsschool_objects.core.domain.entry_csn import UNKNOWN_ENTRY_CSN
from ucsschool_objects.database_models import ObjectVersion as ObjectVersionModel

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

CSN_0 = "20261220114101.000001Z#000000#000#000000"
CSN_1 = "20261220114102.043074Z#000000#000#000000"
CSN_2 = "20261220114103.000001Z#000000#000#000000"
CSN_3 = "20261220114104.000001Z#000000#000#000000"


@pytest.fixture(params=["db_session", "postgres_db_session"])
def versions(request: FixtureRequest) -> SQLAlchemyObjectVersions:
    return SQLAlchemyObjectVersions(cast("AsyncSession", request.getfixturevalue(request.param)))


async def _stored(versions: SQLAlchemyObjectVersions, public_id: uuid.UUID) -> ObjectVersion:
    stored = await versions.get(public_id)
    assert stored is not None
    return stored


async def test_claim_records_the_version_of_an_unknown_object(
    versions: SQLAlchemyObjectVersions,
) -> None:
    public_id = uuid.uuid4()

    assert await versions.claim(public_id, CSN_1) is True

    assert await versions.get(public_id) == ObjectVersion(public_id, CSN_1, False, event_csn=CSN_1)


async def test_get_returns_none_for_an_unknown_object(versions: SQLAlchemyObjectVersions) -> None:
    assert await versions.get(uuid.uuid4()) is None


async def test_claim_accepts_only_a_newer_version(versions: SQLAlchemyObjectVersions) -> None:
    public_id = uuid.uuid4()
    await versions.claim(public_id, CSN_2)

    assert await versions.claim(public_id, CSN_1) is False
    assert await versions.claim(public_id, CSN_2) is False
    assert (await _stored(versions, public_id)).entry_csn == CSN_2
    assert await versions.claim(public_id, CSN_3) is True
    assert (await _stored(versions, public_id)).entry_csn == CSN_3


async def test_claims_in_any_order_end_at_the_newest_version(versions: SQLAlchemyObjectVersions) -> None:
    public_id = uuid.uuid4()

    results = [await versions.claim(public_id, csn) for csn in (CSN_2, CSN_1, CSN_3, CSN_2, CSN_3)]

    assert results == [True, False, True, False, False]
    assert (await _stored(versions, public_id)).entry_csn == CSN_3


async def test_tombstone_of_an_unknown_object_drops_its_late_writes(
    versions: SQLAlchemyObjectVersions,
) -> None:
    public_id = uuid.uuid4()

    assert await versions.tombstone(public_id, CSN_2) is True

    assert await versions.get(public_id) == ObjectVersion(public_id, CSN_2 + "~", True, CSN_2 + "~")
    assert await versions.claim(public_id, CSN_1, create=True) is False
    assert await versions.claim(public_id, CSN_2, create=True) is False


async def test_tombstone_drops_a_late_modify_and_create(versions: SQLAlchemyObjectVersions) -> None:
    public_id = uuid.uuid4()
    await versions.claim(public_id, CSN_2, create=True)

    assert await versions.tombstone(public_id, CSN_2) is True
    assert await versions.claim(public_id, CSN_1) is False
    assert await versions.claim(public_id, CSN_2, create=True) is False
    assert await versions.get(public_id) == ObjectVersion(public_id, CSN_2 + "~", True, CSN_2 + "~")


async def test_tombstone_is_applied_once(versions: SQLAlchemyObjectVersions) -> None:
    public_id = uuid.uuid4()
    await versions.claim(public_id, CSN_1)

    assert await versions.tombstone(public_id, CSN_1) is True
    assert await versions.tombstone(public_id, CSN_1) is False


async def test_tombstone_of_an_older_version_is_dropped(versions: SQLAlchemyObjectVersions) -> None:
    public_id = uuid.uuid4()
    await versions.claim(public_id, CSN_2)

    assert await versions.tombstone(public_id, CSN_1) is False
    assert await versions.get(public_id) == ObjectVersion(public_id, CSN_2, False, CSN_2)


async def test_only_a_newer_create_revives_a_deleted_object(versions: SQLAlchemyObjectVersions) -> None:
    public_id = uuid.uuid4()
    await versions.claim(public_id, CSN_1)
    await versions.tombstone(public_id, CSN_1)

    assert await versions.claim(public_id, CSN_2) is False
    assert (await _stored(versions, public_id)).deleted is True
    assert await versions.claim(public_id, CSN_2, create=True) is True
    assert await versions.get(public_id) == ObjectVersion(public_id, CSN_2, False, CSN_2)


async def test_mark_deleted_keeps_the_version(versions: SQLAlchemyObjectVersions) -> None:
    public_id = uuid.uuid4()
    await versions.claim(public_id, CSN_1)

    await versions.mark_deleted(public_id)

    assert await versions.get(public_id) == ObjectVersion(public_id, CSN_1, True, CSN_1)


async def test_mark_deleted_blocks_a_modify_but_not_the_tombstone_or_a_create(
    versions: SQLAlchemyObjectVersions,
) -> None:
    public_id = uuid.uuid4()
    await versions.claim(public_id, CSN_1)
    await versions.mark_deleted(public_id)

    assert await versions.claim(public_id, CSN_2) is False
    assert await versions.tombstone(public_id, CSN_2) is True
    assert await versions.claim(public_id, CSN_3, create=True) is True
    assert (await _stored(versions, public_id)).deleted is False


async def test_mark_deleted_of_an_unknown_object_blocks_its_late_modify(
    versions: SQLAlchemyObjectVersions,
) -> None:
    public_id = uuid.uuid4()

    await versions.mark_deleted(public_id)

    assert await versions.get(public_id) == ObjectVersion(public_id, UNKNOWN_ENTRY_CSN, deleted=True)
    assert await versions.claim(public_id, CSN_1) is False
    assert await versions.tombstone(public_id, CSN_1) is True


async def test_claim_and_tombstone_reject_an_invalid_entry_csn(
    versions: SQLAlchemyObjectVersions,
) -> None:
    public_id = uuid.uuid4()

    with pytest.raises(InvalidEntryCSN):
        await versions.claim(public_id, "20261220114102Z")
    with pytest.raises(InvalidEntryCSN):
        await versions.tombstone(public_id, "")
    assert await versions.get(public_id) is None


async def test_a_delete_applies_after_a_newer_direct_claim(
    versions: SQLAlchemyObjectVersions,
) -> None:
    public_id = uuid.uuid4()
    await versions.claim(public_id, CSN_1)

    assert await versions.claim(public_id, CSN_2, direct=True) is True
    assert await versions.get(public_id) == ObjectVersion(public_id, CSN_2, False, CSN_1)
    assert await versions.tombstone(public_id, CSN_1) is True
    assert await versions.get(public_id) == ObjectVersion(public_id, CSN_1 + "~", True, CSN_1 + "~")
    assert await versions.claim(public_id, CSN_2) is False


async def test_a_delete_applies_to_an_object_only_claimed_directly(
    versions: SQLAlchemyObjectVersions,
) -> None:
    public_id = uuid.uuid4()

    assert await versions.claim(public_id, CSN_2, direct=True) is True
    assert await versions.get(public_id) == ObjectVersion(public_id, CSN_2, False)
    assert await versions.tombstone(public_id, CSN_1) is True


async def test_an_event_records_its_version_even_if_a_direct_claim_was_newer(
    versions: SQLAlchemyObjectVersions,
) -> None:
    public_id = uuid.uuid4()
    await versions.claim(public_id, CSN_2, direct=True)

    assert await versions.claim(public_id, CSN_1) is False
    assert await versions.claim(public_id, CSN_2) is False
    assert await versions.get(public_id) == ObjectVersion(public_id, CSN_2, False, CSN_2)
    assert await versions.tombstone(public_id, CSN_1) is False


@pytest.mark.parametrize(
    ("create", "dialect"), [(True, postgresql.dialect()), (False, sqlite.dialect())]
)
def test_claim_upsert_compiles_the_guard_into_the_conflict_clause(
    create: bool, dialect: postgresql.dialect | sqlite.dialect
) -> None:
    stmt = _claim_upsert(dialect.name, uuid.uuid4(), CSN_1, create=create, direct=False)

    sql = " ".join(str(stmt.compile(dialect=dialect)).split())

    assert "ON CONFLICT (public_id) DO UPDATE SET" in sql
    assert "WHERE object_version.entry_csn < excluded.entry_csn" in sql
    assert ("object_version.deleted" in sql.split("WHERE")[-1]) is not create
    assert "RETURNING" in sql


def test_tombstone_upsert_compares_with_the_event_version() -> None:
    dialect = postgresql.dialect()
    stmt = _tombstone_upsert(dialect.name, uuid.uuid4(), CSN_1 + "~")

    sql = " ".join(str(stmt.compile(dialect=dialect)).split())

    assert (
        "WHERE object_version.event_csn IS NULL OR object_version.event_csn < excluded.event_csn" in sql
    )


# Concurrency needs separate connections that commit, so these tests run
# against PostgreSQL only and remove their rows themselves.


@pytest.fixture
async def committed_ids(postgres_db_engine: AsyncEngine) -> AsyncGenerator[list[uuid.UUID], None]:
    ids: list[uuid.UUID] = []
    yield ids
    async with postgres_db_engine.begin() as connection:
        await connection.execute(delete(ObjectVersionModel).where(ObjectVersionModel.public_id.in_(ids)))


async def _claim_in_new_session(engine: AsyncEngine, public_id: uuid.UUID, csn: str) -> bool:
    from sqlalchemy.ext.asyncio import AsyncSession

    async with AsyncSession(engine) as session, session.begin():
        return await SQLAlchemyObjectVersions(session).claim(public_id, csn)


async def _wait_blocked(task: asyncio.Task[bool]) -> None:
    await asyncio.sleep(0.3)
    assert not task.done(), "the second writer was not blocked by the first one's claim"


@pytest.mark.parametrize(
    ("first", "second", "second_wins", "final"),
    [(CSN_2, CSN_1, False, CSN_2), (CSN_1, CSN_2, True, CSN_2)],
)
async def test_concurrent_claims_are_serialised_and_end_at_the_newest_version(
    postgres_db_engine: AsyncEngine,
    committed_ids: list[uuid.UUID],
    first: str,
    second: str,
    second_wins: bool,
    final: str,
) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    public_id = uuid.uuid4()
    committed_ids.append(public_id)
    await _claim_in_new_session(postgres_db_engine, public_id, CSN_0)

    async with AsyncSession(postgres_db_engine) as session, session.begin():
        assert await SQLAlchemyObjectVersions(session).claim(public_id, first) is True
        second_writer = asyncio.create_task(_claim_in_new_session(postgres_db_engine, public_id, second))
        await _wait_blocked(second_writer)

    assert await second_writer is second_wins
    async with AsyncSession(postgres_db_engine) as session:
        assert (await _stored(SQLAlchemyObjectVersions(session), public_id)).entry_csn == final


async def test_concurrent_tombstone_drops_a_late_write_of_the_deleted_object(
    postgres_db_engine: AsyncEngine, committed_ids: list[uuid.UUID]
) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    public_id = uuid.uuid4()
    committed_ids.append(public_id)
    await _claim_in_new_session(postgres_db_engine, public_id, CSN_1)

    async with AsyncSession(postgres_db_engine) as session, session.begin():
        assert await SQLAlchemyObjectVersions(session).tombstone(public_id, CSN_1) is True
        late_writer = asyncio.create_task(_claim_in_new_session(postgres_db_engine, public_id, CSN_1))
        await _wait_blocked(late_writer)

    assert await late_writer is False
    async with AsyncSession(postgres_db_engine) as session:
        stored = await _stored(SQLAlchemyObjectVersions(session), public_id)
    assert stored == ObjectVersion(public_id, CSN_1 + "~", True, CSN_1 + "~")
