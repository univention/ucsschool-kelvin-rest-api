# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""The task processing against a real (SQLite) Kelvin DB."""

import sqlite3
import uuid
from collections.abc import AsyncGenerator
from copy import deepcopy
from typing import Any
from unittest.mock import patch

import pytest
from kelvin_connector.sync import SynchronizationManager
from kelvin_connector.tasks import TaskProcessor
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import StaticPool
from ucsschool_objects import Group, LoadSpec, ReferenceNotFound, Role, User
from ucsschool_objects.core.adapters.sqlalchemy import (
    build_kelvin_storage_session_factory,
    sqlalchemy_mapper_factory,
)
from ucsschool_objects.database_models import Base

Payload = dict[str, Any]


def _enable_foreign_keys(dbapi_connection: sqlite3.Connection, _: object) -> None:
    dbapi_connection.execute("PRAGMA foreign_keys=ON")


@pytest.fixture
async def engine() -> AsyncGenerator[AsyncEngine, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    event.listen(engine.sync_engine, "connect", _enable_foreign_keys)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
def manager(engine: AsyncEngine) -> SynchronizationManager:
    return SynchronizationManager(
        storage_factory=build_kelvin_storage_session_factory(engine),
        mapper_factory=sqlalchemy_mapper_factory,
    )


@pytest.fixture
def processor(manager: SynchronizationManager) -> TaskProcessor:
    return TaskProcessor(manager)


def _school(name: str = "testschool") -> Payload:
    return {
        "dn": f"ou={name},dc=test",
        "properties": {
            "univentionObjectIdentifier": str(uuid.uuid4()),
            "name": name,
            "displayName": f"{name} Display",
            "ucsschoolRole": [f"school:school:{name}"],
        },
    }


def _group(**properties: object) -> Payload:
    return {
        "dn": "cn=testschool-1a,cn=klassen,cn=schueler,cn=groups,ou=testschool,dc=test",
        "properties": {
            "univentionObjectIdentifier": str(uuid.uuid4()),
            "name": "testschool-1a",
            "ucsschoolRole": ["school_class:school:testschool"],
            "allowedEmailUsers": [],
            "allowedEmailGroups": [],
            "users": [],
            "mailAddress": None,
            "guardianMemberRoles": [],
            **properties,
        },
    }


def _user(name: str = "student", role: str = "student", **properties: object) -> Payload:
    return {
        "dn": f"uid={name},cn=users,ou=testschool,dc=test",
        "properties": {
            "univentionObjectIdentifier": str(uuid.uuid4()),
            "username": name,
            "firstname": "Test",
            "lastname": "User",
            "disabled": False,
            "school": ["testschool"],
            "ucsschoolRole": [f"{role}:school:testschool"],
            "ucsschoolRecordUID": name,
            "ucsschoolSourceUID": "src",
            "groups": [],
            "ucsschoolLegalWard": [],
            "ucsschoolLegalGuardian": [],
            "mailPrimaryAddress": None,
            **properties,
        },
    }


def _id(payload: Payload) -> str:
    return payload["properties"]["univentionObjectIdentifier"]


async def _stored_ids(engine: AsyncEngine, table: str) -> list[str]:
    async with engine.connect() as connection:
        rows = await connection.execute(text(f'SELECT public_id FROM "{table}"'))
        return [str(uuid.UUID(str(public_id))) for (public_id,) in rows]


async def _related_ids(
    manager: SynchronizationManager, model: type[User | Group], payload: Payload, relation: str
) -> set[str]:
    async with manager.storage_factory.transaction_scope() as session:
        objects = session.groups if model is Group else session.users
        stored = await objects.get(uuid.UUID(_id(payload)), load=LoadSpec.from_model(model))
    return {str(related.public_id) for related in getattr(stored, relation)}


# ── Delete and re-create merged into one event ────────────────────────────────


@pytest.mark.parametrize("operation", ["create", "modify"])
@pytest.mark.parametrize(
    "udm_module, payload, table",
    [
        pytest.param("users/user", _user, "user", id="user"),
        pytest.param("groups/group", _group, "group", id="group"),
        pytest.param("container/ou", _school, "school", id="school"),
    ],
)
async def test_new_object_replaces_the_one_with_the_same_dn(
    engine: AsyncEngine,
    processor: TaskProcessor,
    udm_module: str,
    payload: Any,
    table: str,
    operation: str,
) -> None:
    if table != "school":
        await processor.create("container/ou", _school())
    await processor.create(udm_module, payload())
    new = payload()

    await getattr(processor, operation)(udm_module, new)

    assert await _stored_ids(engine, table) == [_id(new)]


async def test_replaced_object_is_kept_when_the_create_fails(
    engine: AsyncEngine, processor: TaskProcessor
) -> None:
    old, new = _school(), _school()
    await processor.create("container/ou", old)

    with (
        patch("kelvin_connector.sync.School", side_effect=RuntimeError("create failed")),
        pytest.raises(RuntimeError, match="create failed"),
    ):
        await processor.create("container/ou", new)

    assert await _stored_ids(engine, "school") == [_id(old)]


# ── References to objects that don't exist (yet) ──────────────────────────────


async def test_user_event_relinks_member_of_group_after_school_change(
    engine: AsyncEngine, processor: TaskProcessor
) -> None:
    """A group whose school changed before the update kept its members linked to the old school."""
    await processor.create("container/ou", _school())
    await processor.create("container/ou", _school("otherschool"))
    group = _group()
    await processor.create("groups/group", group)
    user = _user(
        school=["testschool", "otherschool"],
        ucsschoolRole=["student:school:testschool", "student:school:otherschool"],
        groups=[group["dn"]],
    )
    await processor.create("users/user", user)

    linked_school = text(
        "SELECT school.name FROM group_member_association"
        " JOIN school_membership ON school_membership.id = school_membership_id"
        " JOIN school ON school.id = school_membership.school_id"
    )
    async with engine.begin() as connection:
        await connection.execute(
            text('UPDATE "group" SET school_id = (SELECT id FROM school WHERE name = :name)'),
            {"name": "otherschool"},
        )
        assert (await connection.execute(linked_school)).scalars().all() == ["testschool"]

    await processor.modify("users/user", user)

    async with engine.connect() as connection:
        assert (await connection.execute(linked_school)).scalars().all() == ["otherschool"]


async def test_retry_stores_a_user_whose_guardian_vanished_mid_sync(
    manager: SynchronizationManager, processor: TaskProcessor
) -> None:
    """The guardian passes the pre-filter, then is deleted before the student is written."""
    await processor.create("container/ou", _school())
    guardian = _user("guardian", "legal_guardian")
    await processor.create("users/user", guardian)
    student = _user(ucsschoolLegalGuardian=[guardian["dn"]])
    fetch_users = SynchronizationManager._fetch_users_by_dns

    async def fetch_then_delete(
        self: SynchronizationManager, dns: Any, label: Any, mapper: Any, storage: Any
    ) -> set[User]:
        users = await fetch_users(self, dns, label, mapper, storage)
        for user in users:
            await storage.users.delete(user.public_id)
        return users

    with (
        patch.object(SynchronizationManager, "_fetch_users_by_dns", fetch_then_delete),
        pytest.raises(ReferenceNotFound),
    ):
        await processor.create("users/user", student)

    await processor.delete("users/user", _id(guardian), guardian["dn"])
    await processor.create("users/user", student)

    assert await _related_ids(manager, User, student, "legal_guardians") == set()


async def _send_with_reference(
    processor: TaskProcessor, operation: str, udm_module: str, payload: Payload, reference: str
) -> None:
    """Send `payload` as a create, or as a modify of the object stored without `reference`."""
    if operation == "modify":
        without = deepcopy(payload)
        without["properties"][reference] = []
        await processor.create(udm_module, without)
    await getattr(processor, operation)(udm_module, payload)


@pytest.mark.parametrize("operation", ["create", "modify"])
async def test_group_event_skips_unknown_member_until_the_member_is_created(
    manager: SynchronizationManager, processor: TaskProcessor, operation: str
) -> None:
    await processor.create("container/ou", _school())
    async with manager.storage_factory.transaction_scope() as session:
        await session.roles.create(Role(name="school_class", display_name={}))
    group = _group()
    student = _user(groups=[group["dn"]])
    group["properties"]["users"] = [student["dn"]]

    await _send_with_reference(processor, operation, "groups/group", group, "users")
    assert await _related_ids(manager, Group, group, "members") == set()

    await processor.create("users/user", student)
    assert await _related_ids(manager, Group, group, "members") == {_id(student)}


@pytest.mark.parametrize("operation", ["create", "modify"])
@pytest.mark.parametrize(
    "relation, reference",
    [("legal_guardians", "ucsschoolLegalGuardian"), ("legal_wards", "ucsschoolLegalWard")],
)
async def test_user_event_skips_unknown_legal_relative_until_the_relative_is_created(
    manager: SynchronizationManager,
    processor: TaskProcessor,
    operation: str,
    relation: str,
    reference: str,
) -> None:
    await processor.create("container/ou", _school())
    student = _user()
    guardian = _user("guardian", "legal_guardian")
    student["properties"]["ucsschoolLegalGuardian"] = [guardian["dn"]]
    guardian["properties"]["ucsschoolLegalWard"] = [student["dn"]]
    first, second = (student, guardian) if relation == "legal_guardians" else (guardian, student)

    await _send_with_reference(processor, operation, "users/user", first, reference)
    assert await _related_ids(manager, User, first, relation) == set()

    await processor.create("users/user", second)
    assert await _related_ids(manager, User, first, relation) == {_id(second)}
