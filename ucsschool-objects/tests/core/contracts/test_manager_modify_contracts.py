# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import copy
import uuid
from datetime import date
from typing import TYPE_CHECKING, cast
from uuid import UUID

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import selectinload
from ucsschool_objects import (
    EntityNotFound,
    Group,
    ReferenceNotFound,
    Role,
    UnsupportedOperation,
    User,
)
from ucsschool_objects.core.adapters.sqlalchemy import (
    SQLAlchemyGroupManager,
    SQLAlchemySchoolManager,
    SQLAlchemyUserManager,
)
from ucsschool_objects.core.adapters.sqlalchemy.managers._shared import (
    extract_public_ids,
    sync_scalar_relation,
)
from ucsschool_objects.core.adapters.sqlalchemy.managers.school_manager import (
    _apply_school_patch,
)
from ucsschool_objects.core.adapters.sqlalchemy.managers.user_manager import (
    _apply_user_patch,
)
from ucsschool_objects.core.adapters.sqlalchemy.mappers.to_domain import (
    to_group,
    to_role,
    to_school,
    to_user,
)
from ucsschool_objects.core.domain.load_spec import LoadSpec
from ucsschool_objects.core.domain.models import SchoolMembership
from ucsschool_objects.core.domain.patch import _create_patch, track_changes
from ucsschool_objects.database_models import (
    Group as GroupModel,
    School as SchoolModel,
    SchoolMembership as SchoolMembershipModel,
    User as UserModel,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from tests.test_types import (
        AsyncGroupFactory,
        AsyncGroupTypeFactory,
        AsyncRoleFactory,
        AsyncSchoolFactory,
        AsyncSchoolMembershipFactory,
        AsyncUserFactory,
    )
    from ucsschool_objects.core.domain.ports.manager import JSONPathOperation

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _bare_school(**overrides: object) -> SchoolModel:
    data: dict[str, object] = {
        "record_uid": "rec",
        "source_uid": "src",
        "name": "school",
        "display_name": "School",
        "educational_servers": ["edu1"],
        "administrative_servers": ["adm1"],
        "class_share_file_server": None,
        "home_share_file_server": None,
    }
    data.update(overrides)
    return SchoolModel(**data)


def _school_patched(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "record_uid": "rec",
        "source_uid": "src",
        "name": "school",
        "display_name": "School",
        "educational_servers": ["edu1"],
        "administrative_servers": ["adm1"],
        "class_share_file_server": None,
        "home_share_file_server": None,
        "udm_properties": {},
    }
    base.update(overrides)
    return base


def _bare_user(**overrides: object) -> UserModel:
    data: dict[str, object] = {
        "record_uid": "rec",
        "source_uid": "src",
        "name": "user",
        "firstname": "First",
        "lastname": "Last",
        "email": None,
        "active": True,
        "birthday": None,
        "expiration_date": None,
    }
    data.update(overrides)
    return UserModel(**data)


def _user_patched(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "record_uid": "rec",
        "source_uid": "src",
        "name": "user",
        "firstname": "First",
        "lastname": "Last",
        "email": None,
        "active": True,
        "birthday": None,
        "expiration_date": None,
        "udm_properties": {},
    }
    base.update(overrides)
    return base


async def _load_group_full(session: AsyncSession, public_id: UUID) -> GroupModel:
    result = await session.execute(
        select(GroupModel)
        .where(GroupModel.public_id == public_id)
        .options(
            selectinload(GroupModel.roles),
            selectinload(GroupModel.school),
            selectinload(GroupModel.member_roles),
            selectinload(GroupModel.members).selectinload(SchoolMembershipModel.user),
            selectinload(GroupModel.allowed_email_senders_users),
            selectinload(GroupModel.allowed_email_senders_groups),
        )
    )
    return result.scalar_one()


# ---------------------------------------------------------------------------
# apply_school_patch — unit tests (no DB required)
# ---------------------------------------------------------------------------


def test_apply_school_patch_updates_scalar_fields() -> None:
    model = _bare_school()
    _apply_school_patch(model, _school_patched(name="new-name", record_uid="new-rec"))
    assert model.name == "new-name"
    assert model.record_uid == "new-rec"


def test_apply_school_patch_sets_nullable_field() -> None:
    model = _bare_school()
    _apply_school_patch(model, _school_patched(class_share_file_server="srv.example.com"))
    assert model.class_share_file_server == "srv.example.com"


def test_apply_school_patch_clears_nullable_field_to_none() -> None:
    model = _bare_school(class_share_file_server="old.example.com")
    _apply_school_patch(model, _school_patched(class_share_file_server=None))
    assert model.class_share_file_server is None


def test_apply_school_patch_replaces_json_list() -> None:
    model = _bare_school()
    _apply_school_patch(model, _school_patched(educational_servers=["edu1", "edu2"]))
    assert model.educational_servers == ["edu1", "edu2"]


def test_apply_school_patch_updates_display_name() -> None:
    model = _bare_school()
    _apply_school_patch(model, _school_patched(display_name="New"))
    assert model.display_name == "New"


# ---------------------------------------------------------------------------
# apply_user_patch — unit tests (no DB required)
# ---------------------------------------------------------------------------


async def test_apply_user_patch_updates_scalar_fields() -> None:
    model = _bare_user()
    await _apply_user_patch(
        model,
        patched=_user_patched(name="newuser", email="new@example.com"),
        current={},
        session=None,  # type: ignore[arg-type]
        operations=[],
    )
    assert model.name == "newuser"
    assert model.email == "new@example.com"


async def test_apply_user_patch_converts_birthday_string_to_date() -> None:
    model = _bare_user()
    await _apply_user_patch(
        model,
        patched=_user_patched(birthday="2000-06-15"),
        current={},
        session=None,  # type: ignore[arg-type]
        operations=[],
    )
    assert model.birthday == date(2000, 6, 15)


async def test_apply_user_patch_converts_expiration_date_string_to_date() -> None:
    model = _bare_user()
    await _apply_user_patch(
        model,
        patched=_user_patched(expiration_date="2030-12-31"),
        current={},
        session=None,  # type: ignore[arg-type]
        operations=[],
    )
    assert model.expiration_date == date(2030, 12, 31)


async def test_apply_user_patch_accepts_none_for_date_fields() -> None:
    model = _bare_user(birthday=date(2000, 1, 1), expiration_date=date(2030, 1, 1))
    await _apply_user_patch(
        model,
        patched=_user_patched(birthday=None, expiration_date=None),
        current={},
        session=None,  # type: ignore[arg-type]
        operations=[],
    )
    assert model.birthday is None
    assert model.expiration_date is None


async def test_apply_user_patch_toggles_active_flag() -> None:
    model = _bare_user(active=True)
    await _apply_user_patch(
        model,
        patched=_user_patched(active=False),
        current={},
        session=None,  # type: ignore[arg-type]
        operations=[],
    )
    assert model.active is False


def test_extract_public_ids_ignores_items_without_public_id() -> None:
    assert extract_public_ids([{}]) == set()


def test_extract_public_ids_reads_public_id_from_objects() -> None:
    public_id = uuid.uuid4()
    assert extract_public_ids([User.minimal(public_id)]) == {public_id}


@pytest.mark.asyncio
async def test_sync_scalar_relation_clears_optional(db_session: AsyncSession) -> None:
    # We use a dummy object and any model class to test the branch in _shared logic
    class Dummy:
        school: SchoolModel | None = None

    model = Dummy()
    model.school = cast("SchoolModel", object())

    def set_school(value: SchoolModel | None) -> None:
        model.school = value

    await sync_scalar_relation(
        db_session,
        "Dummy",
        "school",
        patched_val=None,
        current_val={"public_id": str(uuid.uuid4())},
        target_model=SchoolModel,
        set_relation=set_school,
        mandatory=False,
    )
    assert model.school is None


def test_to_user_returns_none_for_null_birthday() -> None:
    model = _bare_user()  # birthday=None by default
    user = to_user(model)
    assert user.birthday is None


# ---------------------------------------------------------------------------
# SQLAlchemySchoolManager.modify — integration tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_school_manager_modify_name(
    db_session: AsyncSession,
    school_factory: AsyncSchoolFactory,
) -> None:
    school = await school_factory(name="original")
    await SQLAlchemySchoolManager(db_session).modify(
        school.public_id,
        [{"op": "replace", "path": "/name", "value": "updated"}],
    )
    result = (
        await db_session.execute(select(SchoolModel).where(SchoolModel.public_id == school.public_id))
    ).scalar_one()
    assert result.name == "updated"


@pytest.mark.asyncio
async def test_school_manager_modify_educational_servers(
    db_session: AsyncSession,
    school_factory: AsyncSchoolFactory,
) -> None:
    school = await school_factory(educational_servers=["edu1"])
    domain = to_school(school)
    dst = copy.copy(domain)
    dst.educational_servers = {"edu1", "edu2"}
    ops = _create_patch(domain, dst)

    await SQLAlchemySchoolManager(db_session).modify(school.public_id, ops)

    result = (
        await db_session.execute(select(SchoolModel).where(SchoolModel.public_id == school.public_id))
    ).scalar_one()
    assert set(result.educational_servers) == {"edu1", "edu2"}


@pytest.mark.asyncio
async def test_school_manager_modify_not_found_raises(
    db_session: AsyncSession,
) -> None:
    manager = SQLAlchemySchoolManager(db_session)
    missing_id = uuid.uuid4()
    with pytest.raises(EntityNotFound):
        await manager.modify(
            missing_id,
            [{"op": "replace", "path": "/name", "value": "x"}],
        )


# ---------------------------------------------------------------------------
# SQLAlchemyGroupManager.modify — integration tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_group_manager_modify_name(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory(name="original-group")
    await SQLAlchemyGroupManager(db_session).modify(
        group.public_id,
        [{"op": "replace", "path": "/name", "value": "updated-group"}],
    )
    result = (
        await db_session.execute(select(GroupModel).where(GroupModel.public_id == group.public_id))
    ).scalar_one()
    assert result.name == "updated-group"


@pytest.mark.asyncio
async def test_group_manager_modify_has_share(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory(has_share=False)
    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.create_share = True
    ops = _create_patch(group_domain, dst)

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    result = (
        await db_session.execute(select(GroupModel).where(GroupModel.public_id == group.public_id))
    ).scalar_one()
    assert result.has_share is True


@pytest.mark.asyncio
async def test_group_manager_modify_adds_member_role(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    role_factory: AsyncRoleFactory,
) -> None:
    group = await group_factory()
    role = await role_factory()

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.member_roles = {to_role(role)}
    ops = _create_patch(group_domain, dst)

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert any(r.public_id == role.public_id for r in loaded.member_roles)


@pytest.mark.asyncio
async def test_group_manager_modify_members(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    school = await school_factory()
    group = await group_factory(school=school)
    user = await user_factory()
    membership = await school_membership_factory(user=user, school=school)

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.members = {to_user(user)}
    ops = _create_patch(group_domain, dst)

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert any(m.id == membership.id for m in loaded.members)


@pytest.mark.asyncio
async def test_group_manager_modify_members_reads_only_keys_of_member_users(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    school = await school_factory()
    group = await group_factory(school=school)
    user = await user_factory()
    await school_membership_factory(user=user, school=school)
    group_public_id, user_public_id = group.public_id, str(user.public_id)
    db_session.expunge_all()
    statements: list[str] = []

    def record(*args: object) -> None:
        statements.append(cast(str, args[2]))

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", record)
    try:
        await SQLAlchemyGroupManager(db_session).modify(
            group_public_id,
            [{"op": "replace", "path": "/members", "value": [{"public_id": user_public_id}]}],
        )
    finally:
        event.remove(bind, "before_cursor_execute", record)

    user_lookups = [statement for statement in statements if "user.public_id IN" in statement]
    assert user_lookups
    assert not [statement for statement in user_lookups if "user.udm_properties" in statement]


@pytest.mark.asyncio
async def test_group_manager_modify_members_reads_nothing_after_the_memberships(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    school = await school_factory()
    group = await group_factory(school=school)
    users = [await user_factory() for _ in range(2)]
    for user in users:
        await school_membership_factory(user=user, school=school)
    group_public_id = group.public_id
    user_public_ids = [str(user.public_id) for user in users]
    db_session.expunge_all()
    statements: list[str] = []

    def record(*args: object) -> None:
        statements.append(cast(str, args[2]))

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", record)
    try:
        await SQLAlchemyGroupManager(db_session).modify(
            group_public_id,
            [
                {
                    "op": "replace",
                    "path": "/members",
                    "value": [{"public_id": public_id} for public_id in user_public_ids],
                }
            ],
        )
        await db_session.flush()
    finally:
        event.remove(bind, "before_cursor_execute", record)

    membership_lookup = next(
        index
        for index, statement in enumerate(statements)
        if "FROM school_membership" in statement and "school_membership.user_id IN" in statement
    )
    assert [statement.split()[0] for statement in statements[membership_lookup + 1 :]] == ["INSERT"]


@pytest.mark.asyncio
async def test_group_manager_modify_members_links_memberships_to_their_user_and_school(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    school = await school_factory()
    group = await group_factory(school=school)
    user = await user_factory()
    await school_membership_factory(user=user, school=school)
    group_id, group_public_id = group.id, group.public_id
    school_id, user_public_id = school.id, user.public_id
    db_session.expunge_all()

    await SQLAlchemyGroupManager(db_session).modify(
        group_public_id,
        [{"op": "replace", "path": "/members", "value": [{"public_id": str(user_public_id)}]}],
    )

    model = await db_session.get(GroupModel, group_id)
    assert model is not None
    assert [membership.user.public_id for membership in model.members] == [user_public_id]
    assert [membership.school.id for membership in model.members] == [school_id]


@pytest.mark.asyncio
async def test_group_manager_modify_member_without_school_membership_raises(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
) -> None:
    school = await school_factory()
    group = await group_factory(school=school)
    user = await user_factory()

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.members = {to_user(user)}
    ops = _create_patch(group_domain, dst)
    manager = SQLAlchemyGroupManager(db_session)

    with pytest.raises(ReferenceNotFound) as exc_info:
        await manager.modify(group.public_id, ops)
    assert (exc_info.value.object_type, exc_info.value.public_id) == (
        "SchoolMembership",
        f"user={user.public_id}, school={school.public_id}",
    )


@pytest.mark.asyncio
async def test_group_manager_modify_unknown_member_raises(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory()
    fake_uuid = str(uuid.uuid4())
    manager = SQLAlchemyGroupManager(db_session)
    with pytest.raises(ReferenceNotFound) as exc_info:
        await manager.modify(
            group.public_id,
            [{"op": "replace", "path": "/members", "value": [{"public_id": fake_uuid}]}],
        )
    assert (exc_info.value.object_type, exc_info.value.public_id) == ("User", fake_uuid)


@pytest.mark.asyncio
async def test_group_manager_modify_unknown_members_raises_with_all_missing_ids(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory()
    fake_uuids = sorted(str(uuid.uuid4()) for _ in range(3))
    manager = SQLAlchemyGroupManager(db_session)
    with pytest.raises(ReferenceNotFound) as exc_info:
        await manager.modify(
            group.public_id,
            [
                {
                    "op": "replace",
                    "path": "/members",
                    "value": [{"public_id": fake_uuid} for fake_uuid in reversed(fake_uuids)],
                }
            ],
        )
    assert (exc_info.value.public_id, exc_info.value.public_ids) == (
        fake_uuids[0],
        tuple(fake_uuids),
    )


@pytest.mark.asyncio
async def test_group_manager_modify_school_and_members_links_new_school_memberships(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    school_a = await school_factory()
    school_b = await school_factory()
    group = await group_factory(school=school_a)
    user = await user_factory()
    membership = await school_membership_factory(user=user, school=school_b)

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.school = to_school(school_b)
    dst.members = {to_user(user)}
    ops = _create_patch(group_domain, dst, replace_fields=frozenset({"school"}))

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert [m.id for m in loaded.members] == [membership.id]


@pytest.mark.asyncio
async def test_group_manager_modify_school_relinks_unchanged_members(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    school_a = await school_factory()
    school_b = await school_factory()
    user = await user_factory()
    membership_a = await school_membership_factory(user=user, school=school_a)
    membership_b = await school_membership_factory(user=user, school=school_b)
    group = await group_factory(school=school_a, members=[membership_a])

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.school = to_school(school_b)
    ops = _create_patch(group_domain, dst, replace_fields=frozenset({"school"}))

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert [m.id for m in loaded.members] == [membership_b.id]


@pytest.mark.asyncio
async def test_group_manager_modify_allowed_email_senders_users(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    user_factory: AsyncUserFactory,
) -> None:
    group = await group_factory()
    user = await user_factory()

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.allowed_email_senders_users = {to_user(user)}
    ops = _create_patch(group_domain, dst)

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert any(u.id == user.id for u in loaded.allowed_email_senders_users)


@pytest.mark.asyncio
async def test_group_manager_modify_allowed_email_senders_groups(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory()
    sender_group = await group_factory()

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.allowed_email_senders_groups = {
        to_group(await _load_group_full(db_session, sender_group.public_id))
    }
    ops = _create_patch(group_domain, dst)

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert any(g.id == sender_group.id for g in loaded.allowed_email_senders_groups)


@pytest.mark.asyncio
async def test_group_manager_modify_school(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    school_factory: AsyncSchoolFactory,
) -> None:
    school_a = await school_factory()
    school_b = await school_factory()
    group = await group_factory(school=school_a)

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.school = to_school(school_b)
    ops = _create_patch(group_domain, dst, replace_fields=frozenset({"school"}))

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert loaded.school.public_id == school_b.public_id


@pytest.mark.asyncio
async def test_group_manager_modify_members_clear(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    school = await school_factory()
    user = await user_factory()
    membership = await school_membership_factory(user=user, school=school)
    group = await group_factory(school=school, members=[membership])

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.members = set()
    ops = _create_patch(group_domain, dst)

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert len(loaded.members) == 0


@pytest.mark.asyncio
async def test_group_manager_modify_allowed_email_senders_users_clear(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory()
    group = await group_factory(allowed_email_senders_users=[user])

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.allowed_email_senders_users = set()
    ops = _create_patch(group_domain, dst)

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert len(loaded.allowed_email_senders_users) == 0


@pytest.mark.asyncio
async def test_group_manager_modify_allowed_email_senders_groups_clear(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    sender_group = await group_factory()
    group = await group_factory(allowed_email_senders_groups=[sender_group])

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.allowed_email_senders_groups = set()
    ops = _create_patch(group_domain, dst)

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert len(loaded.allowed_email_senders_groups) == 0


@pytest.mark.asyncio
async def test_group_manager_modify_school_null_raises(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory()
    # Manually craft a patch that sets school to null, bypassing create_patch logic
    # if necessary, but actually we just want to see if the manager handles it.
    ops: list[JSONPathOperation] = [{"op": "replace", "path": "/school", "value": None}]

    manager = SQLAlchemyGroupManager(db_session)
    with pytest.raises(ValueError, match="Group.school must not be null"):
        await manager.modify(group.public_id, ops)


@pytest.mark.asyncio
async def test_group_manager_modify_roles(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
    roles_factory: AsyncGroupTypeFactory,
) -> None:
    group = await group_factory()
    new_gt = await roles_factory(name="new-group-type")

    group_domain = to_group(await _load_group_full(db_session, group.public_id))
    dst = copy.copy(group_domain)
    dst.roles = {to_role(new_gt)}
    ops = _create_patch(group_domain, dst)

    await SQLAlchemyGroupManager(db_session).modify(group.public_id, ops)

    loaded = await _load_group_full(db_session, group.public_id)
    assert {r.name for r in loaded.roles} == {new_gt.name}


@pytest.mark.asyncio
async def test_group_manager_modify_roles_not_found_raises(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory()
    fake_uuid = str(uuid.uuid4())
    manager = SQLAlchemyGroupManager(db_session)
    with pytest.raises(ReferenceNotFound):
        await manager.modify(
            group.public_id,
            [{"op": "replace", "path": "/roles", "value": [{"public_id": fake_uuid}]}],
        )


@pytest.mark.asyncio
async def test_group_manager_modify_school_not_found_raises(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory()
    fake_uuid = str(uuid.uuid4())
    manager = SQLAlchemyGroupManager(db_session)
    with pytest.raises(ReferenceNotFound) as exc_info:
        await manager.modify(
            group.public_id,
            [{"op": "replace", "path": "/school", "value": {"public_id": fake_uuid}}],
        )
    assert (exc_info.value.object_type, exc_info.value.public_id) == ("School", fake_uuid)


@pytest.mark.asyncio
async def test_group_manager_modify_unsupported_path_raises(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory()
    manager = SQLAlchemyGroupManager(db_session)
    # Deep patch on school object
    with pytest.raises(UnsupportedOperation, match="via deep patch"):
        await manager.modify(
            group.public_id,
            [{"op": "replace", "path": "/school/name", "value": "x"}],
        )

    # Deep patch on collection
    with pytest.raises(UnsupportedOperation, match="via deep patch"):
        await manager.modify(
            group.public_id,
            [{"op": "replace", "path": "/members/0/name", "value": "x"}],
        )


@pytest.mark.asyncio
async def test_group_manager_modify_not_found_raises(
    db_session: AsyncSession,
) -> None:
    manager = SQLAlchemyGroupManager(db_session)
    missing_id = uuid.uuid4()
    with pytest.raises(EntityNotFound):
        await manager.modify(
            missing_id,
            [{"op": "replace", "path": "/name", "value": "x"}],
        )


# ---------------------------------------------------------------------------
# SQLAlchemyUserManager.modify — integration tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_manager_modify_name(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory(name="original-user")
    await SQLAlchemyUserManager(db_session).modify(
        user.public_id,
        [{"op": "replace", "path": "/name", "value": "updated-user"}],
    )
    result = (
        await db_session.execute(select(UserModel).where(UserModel.public_id == user.public_id))
    ).scalar_one()
    assert result.name == "updated-user"


@pytest.mark.asyncio
async def test_user_manager_modify_birthday(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory(birthday=date(1990, 1, 1))
    domain = to_user(user)
    dst = copy.copy(domain)
    dst.birthday = date(2000, 6, 15)
    ops = _create_patch(domain, dst)

    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    result = (
        await db_session.execute(select(UserModel).where(UserModel.public_id == user.public_id))
    ).scalar_one()
    assert result.birthday == date(2000, 6, 15)


@pytest.mark.asyncio
async def test_user_manager_modify_clears_email_to_none(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory(email="before@example.com")
    domain = to_user(user)
    dst = copy.copy(domain)
    dst.email = None
    ops = _create_patch(domain, dst)

    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    result = (
        await db_session.execute(select(UserModel).where(UserModel.public_id == user.public_id))
    ).scalar_one()
    assert result.email is None


@pytest.mark.asyncio
async def test_user_manager_modify_unsupported_path_raises(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory()
    manager = SQLAlchemyUserManager(db_session)
    with pytest.raises(UnsupportedOperation):
        await manager.modify(
            user.public_id,
            [
                {
                    "op": "replace",
                    "path": "/school_memberships/some-id/school",
                    "value": "x",
                }
            ],
        )


@pytest.mark.asyncio
async def test_user_manager_modify_not_found_raises(
    db_session: AsyncSession,
) -> None:
    manager = SQLAlchemyUserManager(db_session)
    missing_id = uuid.uuid4()
    with pytest.raises(EntityNotFound):
        await manager.modify(
            missing_id,
            [{"op": "replace", "path": "/name", "value": "x"}],
        )


# ---------------------------------------------------------------------------
# modify — validation tests (ORM not mutated on invalid patch)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_school_manager_modify_invalid_name_raises_and_does_not_persist(
    db_session: AsyncSession,
    school_factory: AsyncSchoolFactory,
) -> None:
    school = await school_factory(name="valid-school")
    manager = SQLAlchemySchoolManager(db_session)
    with pytest.raises(ValueError, match="Invalid school name"):
        await manager.modify(
            school.public_id,
            [{"op": "replace", "path": "/name", "value": "invalid name!"}],
        )
    result = (
        await db_session.execute(select(SchoolModel).where(SchoolModel.public_id == school.public_id))
    ).scalar_one()
    assert result.name == "valid-school"


@pytest.mark.asyncio
async def test_group_manager_modify_empty_name_raises_and_does_not_persist(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory(name="valid-group")
    manager = SQLAlchemyGroupManager(db_session)
    with pytest.raises(ValueError, match="Group.name"):
        await manager.modify(
            group.public_id,
            [{"op": "replace", "path": "/name", "value": ""}],
        )
    result = (
        await db_session.execute(select(GroupModel).where(GroupModel.public_id == group.public_id))
    ).scalar_one()
    assert result.name == "valid-group"


@pytest.mark.asyncio
async def test_user_manager_modify_empty_name_raises_and_does_not_persist(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory(name="valid-user")
    manager = SQLAlchemyUserManager(db_session)
    with pytest.raises(ValueError, match="User.name"):
        await manager.modify(
            user.public_id,
            [{"op": "replace", "path": "/name", "value": ""}],
        )
    result = (
        await db_session.execute(select(UserModel).where(UserModel.public_id == user.public_id))
    ).scalar_one()
    assert result.name == "valid-user"


# ---------------------------------------------------------------------------
# SQLAlchemyUserManager.modify — group and legal relation tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_manager_modify_add_school_membership(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
) -> None:
    manager = SQLAlchemyUserManager(db_session)
    db_user = await user_factory()
    db_school = await school_factory()
    school = await SQLAlchemySchoolManager(db_session).get(db_school.public_id)
    user = await manager.get(db_user.public_id, load=LoadSpec.from_attributes("school_memberships"))
    with track_changes(user) as tracker:
        user.school_memberships[db_school.public_id] = SchoolMembership(
            school=school, is_primary=True, roles=set(), groups=set()
        )
    assert tracker.patch
    await manager.modify(db_user.public_id, tracker.patch)
    result = await manager.get(db_user.public_id, load=LoadSpec.from_attributes("school_memberships"))
    assert len(result.school_memberships) == 1
    membership = result.school_memberships[db_school.public_id]
    assert membership.school.public_id == db_school.public_id
    assert membership.is_primary is True


@pytest.mark.asyncio
async def test_user_manager_modify_add_school_membership_with_roles_and_groups(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    group_factory: AsyncGroupFactory,
    role_factory: AsyncRoleFactory,
) -> None:
    """A newly added membership carries its roles and groups along."""
    manager = SQLAlchemyUserManager(db_session)
    db_user = await user_factory()
    db_school = await school_factory()
    db_group = await group_factory()
    db_role = await role_factory()
    school = await SQLAlchemySchoolManager(db_session).get(db_school.public_id)
    user = await manager.get(db_user.public_id, load=LoadSpec.from_attributes("school_memberships"))
    with track_changes(user) as tracker:
        user.school_memberships[db_school.public_id] = SchoolMembership(
            school=school,
            is_primary=False,
            roles={Role.minimal(db_role.public_id)},
            groups={Group.minimal(db_group.public_id)},
        )
    assert tracker.patch
    await manager.modify(db_user.public_id, tracker.patch)

    updated = (
        await db_session.execute(
            select(SchoolMembershipModel)
            .options(
                selectinload(SchoolMembershipModel.groups),
                selectinload(SchoolMembershipModel.roles),
            )
            .where(SchoolMembershipModel.user_id == db_user.id)
        )
    ).scalar_one()
    assert updated.school_id == db_school.id
    assert updated.is_primary is False
    assert {g.public_id for g in updated.groups} == {db_group.public_id}
    assert {r.public_id for r in updated.roles} == {db_role.public_id}


@pytest.mark.asyncio
async def test_user_manager_modify_remove_school_membership(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    group_factory: AsyncGroupFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    user = await user_factory()
    school = await school_factory()
    group = await group_factory()
    await school_membership_factory(user=user, school=school, groups=[group])

    manager = SQLAlchemyUserManager(db_session)
    ops: list[JSONPathOperation] = [{"op": "remove", "path": f"/school_memberships/{school.public_id}"}]
    await manager.modify(user.public_id, ops)

    remaining = (
        (
            await db_session.execute(
                select(SchoolMembershipModel).where(SchoolMembershipModel.user_id == user.id)
            )
        )
        .scalars()
        .all()
    )
    assert remaining == []
    # Only the membership is removed; user, school and group survive.
    result = await manager.get(user.public_id, load=LoadSpec.from_attributes("school_memberships"))
    assert result.school_memberships == {}
    assert (
        await db_session.execute(select(SchoolModel).where(SchoolModel.id == school.id))
    ).scalar_one()
    assert (await db_session.execute(select(GroupModel).where(GroupModel.id == group.id))).scalar_one()


@pytest.mark.asyncio
async def test_user_manager_modify_groups_in_school_membership(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    group_factory: AsyncGroupFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    user = await user_factory()
    school = await school_factory()
    group_a = await group_factory()
    group_b = await group_factory()
    await school_membership_factory(user=user, school=school, groups=[group_a])

    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": f"/school_memberships/{school.public_id}/groups",
            "value": [{"public_id": str(group_b.public_id)}],
        }
    ]
    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    updated = (
        await db_session.execute(
            select(SchoolMembershipModel)
            .options(selectinload(SchoolMembershipModel.groups))
            .where(
                SchoolMembershipModel.user_id == user.id,
                SchoolMembershipModel.school_id == school.id,
            )
        )
    ).scalar_one()
    assert {g.public_id for g in updated.groups} == {group_b.public_id}


@pytest.mark.asyncio
async def test_user_manager_modify_links_single_group_in_school_membership(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    group_factory: AsyncGroupFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    """Element-level op on the groups list (depth 4): link one reference."""
    user = await user_factory()
    school = await school_factory()
    group_a = await group_factory()
    group_b = await group_factory()
    await school_membership_factory(user=user, school=school, groups=[group_a])

    ops: list[JSONPathOperation] = [
        {
            "op": "add",
            "path": f"/school_memberships/{school.public_id}/groups/-",
            "value": {"public_id": str(group_b.public_id)},
        }
    ]
    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    updated = (
        await db_session.execute(
            select(SchoolMembershipModel)
            .options(selectinload(SchoolMembershipModel.groups))
            .where(
                SchoolMembershipModel.user_id == user.id,
                SchoolMembershipModel.school_id == school.id,
            )
        )
    ).scalar_one()
    assert {g.public_id for g in updated.groups} == {group_a.public_id, group_b.public_id}


@pytest.mark.asyncio
async def test_user_manager_modify_membership_is_primary(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    """is_primary lives on the membership itself and is patchable (depth 3)."""
    user = await user_factory()
    school = await school_factory()
    await school_membership_factory(user=user, school=school, is_primary=False)

    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": f"/school_memberships/{school.public_id}/is_primary",
            "value": True,
        }
    ]
    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    updated = (
        await db_session.execute(
            select(SchoolMembershipModel).where(
                SchoolMembershipModel.user_id == user.id,
                SchoolMembershipModel.school_id == school.id,
            )
        )
    ).scalar_one()
    assert updated.is_primary is True


@pytest.mark.asyncio
async def test_user_manager_modify_moves_primary_flag_between_memberships(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    """Flipping the primary school via track_changes emits one is_primary
    replace per kept membership; both are applied."""
    user = await user_factory()
    school_a = await school_factory()
    school_b = await school_factory()
    await school_membership_factory(user=user, school=school_a, is_primary=True)
    await school_membership_factory(user=user, school=school_b, is_primary=False)

    manager = SQLAlchemyUserManager(db_session)
    user_obj = await manager.get(user.public_id, load=LoadSpec.from_attributes("school_memberships"))
    with track_changes(user_obj) as tracker:
        user_obj.school_memberships[school_a.public_id].is_primary = False
        user_obj.school_memberships[school_b.public_id].is_primary = True
    await manager.modify(user.public_id, tracker.patch)

    flags = {
        m.school_id: m.is_primary
        for m in (
            await db_session.execute(
                select(SchoolMembershipModel).where(SchoolMembershipModel.user_id == user.id)
            )
        ).scalars()
    }
    assert flags == {school_a.id: False, school_b.id: True}


@pytest.mark.asyncio
async def test_user_manager_modify_promotes_kept_membership_when_primary_is_removed(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    """The one-primary-per-user constraint is checked per statement, and a
    flush emits deletes after updates — the old primary's removal must be
    flushed before another membership is promoted."""
    user = await user_factory()
    school_a = await school_factory()
    school_b = await school_factory()
    await school_membership_factory(user=user, school=school_a, is_primary=True)
    await school_membership_factory(user=user, school=school_b, is_primary=False)

    manager = SQLAlchemyUserManager(db_session)
    user_obj = await manager.get(user.public_id, load=LoadSpec.from_attributes("school_memberships"))
    with track_changes(user_obj) as tracker:
        del user_obj.school_memberships[school_a.public_id]
        user_obj.school_memberships[school_b.public_id].is_primary = True
    await manager.modify(user.public_id, tracker.patch)

    memberships = (
        (
            await db_session.execute(
                select(SchoolMembershipModel).where(SchoolMembershipModel.user_id == user.id)
            )
        )
        .scalars()
        .all()
    )
    assert [(m.school_id, m.is_primary) for m in memberships] == [(school_b.id, True)]


@pytest.mark.asyncio
async def test_user_manager_modify_moves_user_to_new_primary_school(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    """Replacing the primary membership with one for a new school inserts the
    new membership before the old one's delete is emitted — the removal must
    be flushed first or the primary constraint is violated."""
    user = await user_factory()
    school_a = await school_factory()
    school_b = await school_factory()
    await school_membership_factory(user=user, school=school_a, is_primary=True)

    manager = SQLAlchemyUserManager(db_session)
    school_b_obj = await SQLAlchemySchoolManager(db_session).get(school_b.public_id)
    user_obj = await manager.get(user.public_id, load=LoadSpec.from_attributes("school_memberships"))
    with track_changes(user_obj) as tracker:
        del user_obj.school_memberships[school_a.public_id]
        user_obj.school_memberships[school_b.public_id] = SchoolMembership(
            school=school_b_obj, is_primary=True, roles=set(), groups=set()
        )
    await manager.modify(user.public_id, tracker.patch)

    memberships = (
        (
            await db_session.execute(
                select(SchoolMembershipModel).where(SchoolMembershipModel.user_id == user.id)
            )
        )
        .scalars()
        .all()
    )
    assert [(m.school_id, m.is_primary) for m in memberships] == [(school_b.id, True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("clear_roles", [False, True], ids=["replace-role", "clear-roles"])
async def test_user_manager_modify_roles_in_school_membership(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    role_factory: AsyncRoleFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
    clear_roles: bool,
) -> None:
    user = await user_factory()
    school = await school_factory()
    role_a = await role_factory()
    role_b = await role_factory() if not clear_roles else None
    await school_membership_factory(user=user, school=school, roles=[role_a])

    replacement_roles: list[dict[str, str]]
    expected_public_ids: set[UUID]
    if clear_roles:
        replacement_roles = []
        expected_public_ids = set()
    else:
        assert role_b is not None
        replacement_roles = [{"public_id": str(role_b.public_id)}]
        expected_public_ids = {role_b.public_id}

    ops: list[JSONPathOperation] = [
        cast(
            "JSONPathOperation",
            {
                "op": "replace",
                "path": f"/school_memberships/{school.public_id}/roles",
                "value": replacement_roles,
            },
        )
    ]
    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    updated = (
        await db_session.execute(
            select(SchoolMembershipModel)
            .options(selectinload(SchoolMembershipModel.roles))
            .where(
                SchoolMembershipModel.user_id == user.id,
                SchoolMembershipModel.school_id == school.id,
            )
        )
    ).scalar_one()
    assert {r.public_id for r in updated.roles} == expected_public_ids


@pytest.mark.asyncio
async def test_user_manager_modify_school_membership_group_deep_attribute_raises(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory()
    manager = SQLAlchemyUserManager(db_session)
    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": f"/school_memberships/{uuid.uuid4()}/groups/0/name",
            "value": "x",
        }
    ]
    with pytest.raises(UnsupportedOperation):
        await manager.modify(user.public_id, ops)


@pytest.mark.asyncio
async def test_user_manager_modify_school_membership_role_deep_attribute_raises(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory()
    manager = SQLAlchemyUserManager(db_session)
    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": f"/school_memberships/{uuid.uuid4()}/roles/0/name",
            "value": "x",
        }
    ]
    with pytest.raises(UnsupportedOperation):
        await manager.modify(user.public_id, ops)


@pytest.mark.asyncio
async def test_user_manager_modify_school_membership_unsupported_field_path_raises(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory()
    manager = SQLAlchemyUserManager(db_session)
    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": f"/school_memberships/{uuid.uuid4()}/school/name",
            "value": "x",
        }
    ]
    with pytest.raises(UnsupportedOperation):
        await manager.modify(user.public_id, ops)


@pytest.mark.asyncio
async def test_user_manager_modify_legal_guardians(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    guardian_a = await user_factory()
    guardian_b = await user_factory()
    user = await user_factory(legal_guardians=[guardian_a])

    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": "/legal_guardians",
            "value": [{"public_id": str(guardian_b.public_id)}],
        }
    ]
    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    updated = (
        await db_session.execute(
            select(UserModel)
            .options(selectinload(UserModel.legal_guardians))
            .where(UserModel.public_id == user.public_id)
        )
    ).scalar_one()
    assert {g.public_id for g in updated.legal_guardians} == {guardian_b.public_id}


@pytest.mark.asyncio
async def test_user_manager_modify_legal_guardians_deep_attribute_raises(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory()
    manager = SQLAlchemyUserManager(db_session)
    with pytest.raises(UnsupportedOperation):
        await manager.modify(
            user.public_id,
            [{"op": "replace", "path": "/legal_guardians/0/name", "value": "x"}],
        )


@pytest.mark.asyncio
async def test_user_manager_modify_legal_wards(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    ward_a = await user_factory()
    ward_b = await user_factory()
    user = await user_factory(legal_wards=[ward_a])

    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": "/legal_wards",
            "value": [{"public_id": str(ward_b.public_id)}],
        }
    ]
    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    updated = (
        await db_session.execute(
            select(UserModel)
            .options(selectinload(UserModel.legal_wards))
            .where(UserModel.public_id == user.public_id)
        )
    ).scalar_one()
    assert {w.public_id for w in updated.legal_wards} == {ward_b.public_id}


@pytest.mark.asyncio
@pytest.mark.parametrize("relation", ["legal_guardians", "legal_wards"])
async def test_user_manager_modify_add_legal_relation_via_track_changes(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    relation: str,
) -> None:
    """Adding a guardian/ward to a user that has none, via the track_changes flow."""
    manager = SQLAlchemyUserManager(db_session)
    db_user = await user_factory()
    db_related = await user_factory()
    user = await manager.get(db_user.public_id, load=LoadSpec.from_attributes(relation))
    with track_changes(user) as tracker:
        getattr(user, relation).add(User.minimal(db_related.public_id))
    assert tracker.patch
    await manager.modify(db_user.public_id, tracker.patch)
    result = await manager.get(db_user.public_id, load=LoadSpec.from_attributes(relation))
    assert {u.public_id for u in getattr(result, relation)} == {db_related.public_id}


@pytest.mark.asyncio
@pytest.mark.parametrize("relation", ["legal_guardians", "legal_wards"])
async def test_user_manager_modify_legal_relation_not_found_raises(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    relation: str,
) -> None:
    user = await user_factory()
    fake_uuid = str(uuid.uuid4())
    manager = SQLAlchemyUserManager(db_session)
    with pytest.raises(ReferenceNotFound) as exc_info:
        await manager.modify(
            user.public_id,
            [{"op": "replace", "path": f"/{relation}", "value": [{"public_id": fake_uuid}]}],
        )
    assert (exc_info.value.object_type, exc_info.value.public_id) == ("User", fake_uuid)


@pytest.mark.asyncio
async def test_user_manager_modify_legal_wards_deep_attribute_raises(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory()
    manager = SQLAlchemyUserManager(db_session)
    with pytest.raises(UnsupportedOperation):
        await manager.modify(
            user.public_id,
            [{"op": "replace", "path": "/legal_wards/0/name", "value": "x"}],
        )


@pytest.mark.asyncio
async def test_user_manager_modify_groups_unchanged_is_noop(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    group_factory: AsyncGroupFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    user = await user_factory()
    school = await school_factory()
    group_a = await group_factory()
    await school_membership_factory(user=user, school=school, groups=[group_a])

    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": f"/school_memberships/{school.public_id}/groups",
            "value": [{"public_id": str(group_a.public_id)}],
        }
    ]
    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    updated = (
        await db_session.execute(
            select(SchoolMembershipModel)
            .options(selectinload(SchoolMembershipModel.groups))
            .where(
                SchoolMembershipModel.user_id == user.id,
                SchoolMembershipModel.school_id == school.id,
            )
        )
    ).scalar_one()
    assert {g.public_id for g in updated.groups} == {group_a.public_id}


@pytest.mark.asyncio
async def test_user_manager_modify_groups_clear(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
    school_factory: AsyncSchoolFactory,
    group_factory: AsyncGroupFactory,
    school_membership_factory: AsyncSchoolMembershipFactory,
) -> None:
    user = await user_factory()
    school = await school_factory()
    group_a = await group_factory()
    await school_membership_factory(user=user, school=school, groups=[group_a])

    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": f"/school_memberships/{school.public_id}/groups",
            "value": [],
        }
    ]
    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    updated = (
        await db_session.execute(
            select(SchoolMembershipModel)
            .options(selectinload(SchoolMembershipModel.groups))
            .where(
                SchoolMembershipModel.user_id == user.id,
                SchoolMembershipModel.school_id == school.id,
            )
        )
    ).scalar_one()
    assert updated.groups == []


@pytest.mark.asyncio
async def test_user_manager_modify_legal_guardians_noop(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    guardian = await user_factory()
    user = await user_factory(legal_guardians=[guardian])

    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": "/legal_guardians",
            "value": [{"public_id": str(guardian.public_id)}],
        }
    ]
    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    updated = (
        await db_session.execute(
            select(UserModel)
            .options(selectinload(UserModel.legal_guardians))
            .where(UserModel.public_id == user.public_id)
        )
    ).scalar_one()
    assert {g.public_id for g in updated.legal_guardians} == {guardian.public_id}


@pytest.mark.asyncio
async def test_user_manager_modify_legal_wards_clear(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    ward = await user_factory()
    user = await user_factory(legal_wards=[ward])

    ops: list[JSONPathOperation] = [
        {
            "op": "replace",
            "path": "/legal_wards",
            "value": [],
        }
    ]
    await SQLAlchemyUserManager(db_session).modify(user.public_id, ops)

    updated = (
        await db_session.execute(
            select(UserModel)
            .options(selectinload(UserModel.legal_wards))
            .where(UserModel.public_id == user.public_id)
        )
    ).scalar_one()
    assert updated.legal_wards == []


# ---------------------------------------------------------------------------
# delete — integration tests (school, group, user)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_school_manager_delete_removes_row(
    db_session: AsyncSession,
    school_factory: AsyncSchoolFactory,
) -> None:
    school = await school_factory()
    await SQLAlchemySchoolManager(db_session).delete(school.public_id)
    result = (
        await db_session.execute(select(SchoolModel).where(SchoolModel.public_id == school.public_id))
    ).scalar_one_or_none()
    assert result is None


@pytest.mark.asyncio
async def test_school_manager_delete_not_found_raises(
    db_session: AsyncSession,
) -> None:
    manager = SQLAlchemySchoolManager(db_session)
    missing_id = uuid.uuid4()
    with pytest.raises(EntityNotFound):
        await manager.delete(missing_id)


@pytest.mark.asyncio
async def test_group_manager_delete_removes_row(
    db_session: AsyncSession,
    group_factory: AsyncGroupFactory,
) -> None:
    group = await group_factory()
    await SQLAlchemyGroupManager(db_session).delete(group.public_id)
    result = (
        await db_session.execute(select(GroupModel).where(GroupModel.public_id == group.public_id))
    ).scalar_one_or_none()
    assert result is None


@pytest.mark.asyncio
async def test_group_manager_delete_not_found_raises(
    db_session: AsyncSession,
) -> None:
    manager = SQLAlchemyGroupManager(db_session)
    missing_id = uuid.uuid4()
    with pytest.raises(EntityNotFound):
        await manager.delete(missing_id)


@pytest.mark.asyncio
async def test_user_manager_delete_removes_row(
    db_session: AsyncSession,
    user_factory: AsyncUserFactory,
) -> None:
    user = await user_factory()
    await SQLAlchemyUserManager(db_session).delete(user.public_id)
    result = (
        await db_session.execute(select(UserModel).where(UserModel.public_id == user.public_id))
    ).scalar_one_or_none()
    assert result is None


@pytest.mark.asyncio
async def test_user_manager_delete_not_found_raises(
    db_session: AsyncSession,
) -> None:
    manager = SQLAlchemyUserManager(db_session)
    missing_id = uuid.uuid4()
    with pytest.raises(EntityNotFound):
        await manager.delete(missing_id)
