# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from pytest import FixtureRequest
from sqlalchemy import delete, select
from ucsschool_objects.core.adapters.sqlalchemy.managers.school_manager import (
    SQLAlchemySchoolManager,
)
from ucsschool_objects.database_models import (
    Group as GroupModel,
    School as SchoolModel,
    User as UserModel,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture(params=["db_session", "postgres_db_session"])
def session(request: FixtureRequest) -> AsyncSession:
    return cast("AsyncSession", request.getfixturevalue(request.param))


async def test_deleting_a_school_deletes_its_groups(session: AsyncSession, group_factory: Any) -> None:
    group = await group_factory(db_session=session)

    _ = await session.execute(delete(SchoolModel).where(SchoolModel.id == group.school_id))

    assert (await session.execute(select(GroupModel.id))).scalars().all() == []


async def test_deleting_a_school_deletes_the_users_whose_primary_school_it_is(
    session: AsyncSession, school_membership_factory: Any
) -> None:
    living_here = await school_membership_factory(db_session=session, is_primary=True)
    school = living_here.school
    visiting = await school_membership_factory(db_session=session, school=school)
    _ = await school_membership_factory(db_session=session, user=visiting.user, is_primary=True)

    await SQLAlchemySchoolManager(session).delete(school.public_id)

    assert (await session.execute(select(UserModel.id))).scalars().all() == [visiting.user.id]
