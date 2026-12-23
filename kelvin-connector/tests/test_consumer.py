# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import sqlite3
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import udm_samples
from kelvin_connector.consumer import KelvinConnectorEventHandler, KelvinConsumerModule
from kelvin_connector.models import (
    GroupPayload,
    SchoolPayload,
    UserPayload,
    UserProperties,
)
from kelvin_connector.sync import SynchronizationManager
from provisioning_consumer_lib import AttributeMapping, UDMEventHandler
from provisioning_consumer_lib.consumer import QueryEventObject
from pydantic import ValidationError
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import StaticPool
from ucsschool_objects import Group, LoadSpec, ObjectType, ReferenceNotFound, Role, User
from ucsschool_objects.core.adapters.sqlalchemy import (
    build_kelvin_storage_session_factory,
    sqlalchemy_mapper_factory,
)
from ucsschool_objects.database_models import Base

_TS = "2024-01-01T00:00:00"
_CSN = "20240101000000.000000Z#000000#000#000000"
_LATER_CSN = "20240101000001.000000Z#000000#000#000000"


def _uid() -> str:
    return str(uuid.uuid4())


def _meta() -> dict:
    return {
        "publisher_name": "test",
        "ts": _TS,
        "realm": "udm",
        "topic": "users/user",
        "sequence_number": 1,
        "num_delivered": 1,
    }


def _user_payload(uid: str | None = None) -> AttributeMapping:
    return {
        "objectType": "users/user",
        "dn": "uid=testuser,cn=users,dc=test",
        "id": "testuser",
        "position": "cn=users,dc=test",
        "properties": {
            "univentionObjectIdentifier": uid or _uid(),
            "entryCSN": _CSN,
            "username": "testuser",
            "firstname": "Test",
            "lastname": "User",
            "disabled": False,
            "school": ["testschool"],
            "ucsschoolRole": ["teacher:school:testschool"],
            "ucsschoolRecordUID": "testuser",
            "ucsschoolSourceUID": "src",
            "groups": [],
            "ucsschoolLegalWard": [],
            "ucsschoolLegalGuardian": [],
            "mailPrimaryAddress": "",
        },
    }


def _group_payload(uid: str | None = None) -> AttributeMapping:
    return {
        "objectType": "groups/group",
        "dn": "cn=testgroup,cn=klassen,dc=test",
        "id": "testgroup",
        "position": "cn=klassen,dc=test",
        "properties": {
            "univentionObjectIdentifier": uid or _uid(),
            "entryCSN": _CSN,
            "name": "testgroup",
            "ucsschoolRole": ["school_class:school:testschool"],
            "allowedEmailUsers": [],
            "allowedEmailGroups": [],
            "users": [],
            "mailAddress": None,
            "guardianMemberRoles": [],
        },
    }


def _host_group_payload(uid: str | None = None) -> AttributeMapping:
    return {
        "objectType": "groups/group",
        "dn": "cn=OUdemoschool-DC-Edukativnetz,cn=ucsschool,cn=groups,dc=test",
        "id": "OUdemoschool-DC-Edukativnetz",
        "position": "cn=ucsschool,cn=groups,dc=test",
        "name": "OUdemoschool-DC-Edukativnetz",
        "properties": {
            "univentionObjectIdentifier": uid or _uid(),
            "entryCSN": _CSN,
            "name": "OUdemoschool-DC-Edukativnetz",
            "description": "DC host group for demoschool",
            "hosts": [],
        },
    }


def _school_payload(uid: str | None = None) -> AttributeMapping:
    return {
        "objectType": "container/ou",
        "dn": "ou=testschool,dc=test",
        "position": "dc=test",
        "id": "testschool",
        "properties": {
            "univentionObjectIdentifier": uid or _uid(),
            "entryCSN": _CSN,
            "name": "testschool",
            "displayName": "testschool Display",
        },
    }


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def sync_manager():
    return AsyncMock()


def _enable_foreign_keys(dbapi_connection: sqlite3.Connection, _: object) -> None:
    _ = dbapi_connection.execute("PRAGMA foreign_keys=ON")


@asynccontextmanager
async def _memory_engine() -> AsyncGenerator[AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    event.listen(engine.sync_engine, "connect", _enable_foreign_keys)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with build_kelvin_storage_session_factory(engine).transaction_scope() as session:
        await session.roles.create(Role(name="school_class", display_name={}))
    try:
        yield engine
    finally:
        await engine.dispose()


def _db_handler(engine: AsyncEngine) -> KelvinConnectorEventHandler:
    manager = SynchronizationManager(
        storage_factory=build_kelvin_storage_session_factory(engine),
        mapper_factory=sqlalchemy_mapper_factory,
    )
    return KelvinConnectorEventHandler(manager, MagicMock())


@pytest.fixture
async def sqlite_engine() -> AsyncIterator[AsyncEngine]:
    async with _memory_engine() as engine:
        yield engine


@pytest.fixture
def handler(sync_manager):
    return KelvinConnectorEventHandler(sync_manager, MagicMock())


# ── is_relevant ───────────────────────────────────────────────────────────────


async def test_is_relevant_unknown_topic_returns_false(handler):
    event = {
        "topic": "unknown/type",
        "sequence_number": 1,
        "body": {"new": {"properties": {"ucsschoolRole": ["t"]}}},
    }
    assert await handler.is_relevant(event) is False


async def test_is_relevant_no_properties_returns_false(handler):
    event = {"topic": "users/user", "sequence_number": 1, "body": {"new": {}}}
    assert await handler.is_relevant(event) is False


async def test_is_relevant_no_ucsschool_role_returns_false(handler):
    event = {"topic": "users/user", "sequence_number": 1, "body": {"new": {"properties": {}}}}
    assert await handler.is_relevant(event) is False


async def test_is_relevant_reads_properties_from_old(handler):
    event = {
        "topic": "users/user",
        "sequence_number": 1,
        "body": {"old": {"properties": {"ucsschoolRole": ["teacher:school:DEMOSCHOOL"]}}},
    }
    assert await handler.is_relevant(event) is True


async def test_is_relevant_falls_back_to_new_when_old_has_no_properties(handler):
    event = {
        "topic": "users/user",
        "sequence_number": 1,
        "body": {
            "old": {},
            "new": {"properties": {"ucsschoolRole": ["teacher:school:DEMOSCHOOL"]}},
        },
    }
    assert await handler.is_relevant(event) is True


async def test_is_relevant_returns_true_for_user_topic(handler):
    event = {
        "topic": "users/user",
        "sequence_number": 1,
        "body": {"new": {"properties": {"ucsschoolRole": ["teacher:school:DEMOSCHOOL"]}}},
    }
    assert await handler.is_relevant(event) is True


async def test_is_relevant_skips_exam_user(handler):
    # Exam users are temporary copies and must not be cached.
    event = {
        "topic": "users/user",
        "sequence_number": 1,
        "body": {
            "new": {
                "properties": {
                    "ucsschoolRole": [
                        "exam_user:school:DEMOSCHOOL",
                        "exam_user:exam:demo-DEMOSCHOOL",
                    ]
                }
            }
        },
    }
    assert await handler.is_relevant(event) is False


async def test_is_relevant_returns_true_for_ou_topic(handler):
    event = {
        "topic": "container/ou",
        "sequence_number": 1,
        "body": {"new": {"properties": {"ucsschoolRole": ["school_admin:school:DEMOSCHOOL"]}}},
    }
    assert await handler.is_relevant(event) is True


async def test_is_relevant_group_with_school_class_role(handler):
    event = {
        "topic": "groups/group",
        "sequence_number": 1,
        "body": {"new": {"properties": {"ucsschoolRole": ["school_class:school:DEMOSCHOOL"]}}},
    }
    assert await handler.is_relevant(event) is True


async def test_is_relevant_group_with_workgroup_role(handler):
    event = {
        "topic": "groups/group",
        "sequence_number": 1,
        "body": {"new": {"properties": {"ucsschoolRole": ["workgroup:school:DEMOSCHOOL"]}}},
    }
    assert await handler.is_relevant(event) is True


async def test_is_relevant_group_with_unmatched_role_returns_false(handler):
    event = {
        "topic": "groups/group",
        "sequence_number": 1,
        "body": {"new": {"properties": {"ucsschoolRole": ["other_role:school:DEMOSCHOOL"]}}},
    }
    assert await handler.is_relevant(event) is False


@pytest.mark.parametrize(
    "old_roles,new_roles,relevant",
    [
        (None, ["student:school:DEMOSCHOOL"], True),
        (["student:school:DEMOSCHOOL"], None, True),
        (["exam_user:school:DEMOSCHOOL"], None, False),
        (None, None, False),
        ([], ["student:school:DEMOSCHOOL"], True),
        (["student:school:DEMOSCHOOL"], [], True),
        ([], [], False),
    ],
    ids=[
        "promotion",
        "demotion",
        "exam-user-demotion",
        "never-a-school-user",
        "promotion-from-empty",
        "demotion-to-empty",
        "never-a-school-user-empty",
    ],
)
async def test_is_relevant_with_role_on_one_side_only(
    handler: KelvinConnectorEventHandler,
    old_roles: list[str] | None,
    new_roles: list[str] | None,
    relevant: bool,
) -> None:
    def properties(roles: list[str] | None) -> dict[str, object]:
        return {"username": "u"} if roles is None else {"username": "u", "ucsschoolRole": roles}

    body = {"old": {"properties": properties(old_roles)}, "new": {"properties": properties(new_roles)}}
    assert await handler.is_relevant(_queue_event(body=body)) is relevant


# ── handle_event ──────────────────────────────────────────────────────────────


def _queue_event(
    num_delivered: int = 1, body: dict | None = None, topic: str = "users/user"
) -> QueryEventObject:
    return {
        "publisher_name": "udm-listener",
        "ts": _TS,
        "realm": "udm",
        "topic": topic,
        "sequence_number": 42,
        "num_delivered": num_delivered,
        "body": body if body is not None else {"old": None, "new": _user_payload()},
    }


async def test_handle_event_delegates_to_super(handler):
    event = {"topic": "users/user", "body": {}}
    with patch.object(UDMEventHandler, "handle_event", new_callable=AsyncMock, return_value=True):
        assert await handler.handle_event(event) is True


async def test_handle_event_propagates_validation_error(handler):
    """Malformed events are no longer swallowed — what happens to a failed
    event is decided by KelvinConsumerModule."""
    payload = _user_payload()
    payload["properties"]["univentionObjectIdentifier"] = "not-a-uuid"
    event = _queue_event(body={"old": None, "new": payload})
    with pytest.raises(ValidationError):
        await handler.handle_event(event)


async def test_handle_event_propagates_handler_error_without_duplicate_logging(handler, sync_manager):
    sync_manager.handle_user_create.side_effect = RuntimeError("boom")
    event = _queue_event()
    with pytest.raises(RuntimeError, match="boom"):
        await handler.handle_event(event)


# ── _handle_create ────────────────────────────────────────────────────────────


async def test_handle_create_user(handler, sync_manager):
    await handler._handle_create(_meta(), _user_payload())
    sync_manager.handle_user_create.assert_called_once()


async def test_handle_create_group(handler, sync_manager):
    await handler._handle_create(_meta(), _group_payload())
    sync_manager.handle_group_create.assert_called_once()


async def test_handle_create_school(handler, sync_manager):
    await handler._handle_create(_meta(), _school_payload())
    sync_manager.handle_school_create.assert_called_once()


async def test_handle_create_unknown_type_logs_error(handler, sync_manager):
    payload = {"objectType": "unknown/type", "dn": "cn=x,dc=test", "properties": {}}
    await handler._handle_create(_meta(), payload)
    sync_manager.handle_user_event.assert_not_called()
    sync_manager.handle_group_event.assert_not_called()
    sync_manager.handle_school_event.assert_not_called()


# ── _handle_modify ────────────────────────────────────────────────────────────


async def test_handle_modify_user(handler, sync_manager):
    p = _user_payload()
    await handler._handle_modify(_meta(), p, p, has_moved=False)
    sync_manager.handle_user_modify.assert_called_once()


async def test_handle_modify_group(handler, sync_manager):
    p = _group_payload()
    await handler._handle_modify(_meta(), p, p, has_moved=False)
    sync_manager.handle_group_modify.assert_called_once()


async def test_handle_modify_school(handler, sync_manager):
    p = _school_payload()
    await handler._handle_modify(_meta(), p, p, has_moved=False)
    sync_manager.handle_school_modify.assert_called_once()


@pytest.mark.parametrize(
    "payload,kind",
    [
        (_user_payload, "user"),
        (_group_payload, "group"),
        (_school_payload, "school"),
    ],
)
async def test_handle_modify_with_changed_identifier_replaces(
    handler: KelvinConnectorEventHandler,
    sync_manager: AsyncMock,
    payload: Callable[[str], AttributeMapping],
    kind: str,
) -> None:
    old_id, new_id = _uid(), _uid()
    assert await handler.handle_event(
        _queue_event(body={"old": payload(old_id), "new": payload(new_id)})
    )
    (replace,) = sync_manager.mock_calls
    delete, modify = replace.args
    assert replace[0] == f"handle_{kind}_replace"
    assert str(delete.old.properties.univentionObjectIdentifier) == old_id
    assert str(modify.new.properties.univentionObjectIdentifier) == new_id


async def test_handle_modify_with_changed_identifier_of_host_group_creates(
    handler: KelvinConnectorEventHandler, sync_manager: AsyncMock
) -> None:
    old = _host_group_payload(_uid())
    del old["properties"]["hosts"]
    assert await handler.handle_event(
        _queue_event(body={"old": old, "new": _host_group_payload(_uid())})
    )
    assert [c[0] for c in sync_manager.mock_calls] == ["handle_host_group_create"]


@pytest.mark.parametrize(
    "drop_old_identifier", [False, True], ids=["same-identifier", "old-without-identifier"]
)
async def test_handle_modify_without_identifier_change_does_not_delete(
    handler: KelvinConnectorEventHandler, sync_manager: AsyncMock, drop_old_identifier: bool
) -> None:
    new_id = _uid()
    old = _school_payload(new_id)
    if drop_old_identifier:
        del old["properties"]["univentionObjectIdentifier"]
    assert await handler.handle_event(_queue_event(body={"old": old, "new": _school_payload(new_id)}))
    assert [c[0] for c in sync_manager.mock_calls] == ["handle_school_modify"]


@pytest.mark.parametrize("payload,kind", [(_user_payload, "user"), (_group_payload, "group")])
@pytest.mark.parametrize("empty", [False, True], ids=["missing-role", "empty-role"])
async def test_handle_modify_without_role_demotes(
    handler: KelvinConnectorEventHandler,
    sync_manager: AsyncMock,
    payload: Callable[[str], AttributeMapping],
    kind: str,
    empty: bool,
) -> None:
    uid = _uid()
    new = payload(uid)
    del new["properties"]["ucsschoolRole"]
    if empty:
        new["properties"]["ucsschoolRole"] = []
    new["properties"]["entryCSN"] = _LATER_CSN
    body = {"old": payload(uid), "new": new}
    assert await handler.is_relevant(_queue_event(body=body))
    assert await handler.handle_event(_queue_event(body=body))
    (demote,) = sync_manager.mock_calls
    assert demote[0] == f"handle_{kind}_demote"
    (event,) = demote.args
    assert str(event.new.properties.univentionObjectIdentifier) == uid
    assert event.new.properties.entryCSN == _LATER_CSN


@pytest.mark.parametrize("payload,kind", [(_user_payload, "user"), (_group_payload, "group")])
async def test_handle_modify_without_role_and_changed_identifier_deletes(
    handler: KelvinConnectorEventHandler,
    sync_manager: AsyncMock,
    payload: Callable[[str], AttributeMapping],
    kind: str,
) -> None:
    old_id = _uid()
    new = payload(_uid())
    del new["properties"]["ucsschoolRole"]
    assert await handler.handle_event(_queue_event(body={"old": payload(old_id), "new": new}))
    (delete,) = sync_manager.mock_calls
    assert delete[0] == f"handle_{kind}_delete"
    assert str(delete.args[0].old.properties.univentionObjectIdentifier) == old_id


async def test_handle_modify_unknown_type_logs_error(handler, sync_manager):
    payload = {"objectType": "unknown/type", "dn": "cn=x,dc=test", "properties": {}}
    await handler._handle_modify(_meta(), payload, payload, has_moved=False)
    sync_manager.handle_user_event.assert_not_called()
    sync_manager.handle_group_event.assert_not_called()
    sync_manager.handle_school_event.assert_not_called()


# ── _handle_remove ────────────────────────────────────────────────────────────


async def test_handle_remove_user(handler, sync_manager):
    await handler._handle_remove(_meta(), _user_payload())
    sync_manager.handle_user_delete.assert_called_once()


async def test_handle_remove_group(handler, sync_manager):
    await handler._handle_remove(_meta(), _group_payload())
    sync_manager.handle_group_delete.assert_called_once()


async def test_handle_remove_school(handler, sync_manager):
    await handler._handle_remove(_meta(), _school_payload())
    sync_manager.handle_school_delete.assert_called_once()


async def test_handle_remove_user_with_malformed_state_still_dispatches(handler, sync_manager):
    """Deletion only needs the identifier: a user whose remaining LDAP state
    is malformed must still be removable from the cache — a dropped delete
    event leaves a stale row no future event can repair (e.g. one that holds
    a unique email forever)."""
    uid = _uid()
    payload = _user_payload(uid)
    payload["properties"]["firstname"] = None
    payload["properties"]["ucsschoolRole"] = ["123"]

    await handler._handle_remove(_meta(), payload)

    sync_manager.handle_user_delete.assert_called_once()
    event = sync_manager.handle_user_delete.call_args[0][0]
    assert str(event.old.properties.univentionObjectIdentifier) == uid
    assert event.old.properties.username == "testuser"


async def test_handle_remove_group_with_malformed_state_still_dispatches(handler, sync_manager):
    payload = _group_payload()
    payload["properties"]["ucsschoolRole"] = ["123"]

    await handler._handle_remove(_meta(), payload)

    sync_manager.handle_group_delete.assert_called_once()
    event = sync_manager.handle_group_delete.call_args[0][0]
    assert event.old.properties.name == "testgroup"


async def test_handle_remove_unknown_type_logs_error(handler, sync_manager):
    payload = {"objectType": "unknown/type", "dn": "cn=x,dc=test", "properties": {}}
    await handler._handle_remove(_meta(), payload)
    sync_manager.handle_user_event.assert_not_called()
    sync_manager.handle_group_event.assert_not_called()
    sync_manager.handle_school_event.assert_not_called()


# ── Host group events ─────────────────────────────────────────────────────────


async def test_is_relevant_group_with_host_group_name_returns_true(handler):
    event = {
        "topic": "groups/group",
        "sequence_number": 1,
        "body": {
            "old": {"properties": {"ucsschoolRole": []}},
            "new": {
                "properties": {
                    "ucsschoolRole": [],
                    "name": "OUdemoschool-DC-Edukativnetz",
                }
            },
        },
    }
    assert await handler.is_relevant(event) is True


async def test_is_relevant_both_old_and_new_have_ucsschool_role(handler):
    event = {
        "topic": "groups/group",
        "sequence_number": 1,
        "body": {
            "old": {"properties": {"ucsschoolRole": ["school_class:school:demoschool"]}},
            "new": {"properties": {"ucsschoolRole": ["school_class:school:demoschool"]}},
        },
    }
    assert await handler.is_relevant(event) is True


async def test_handle_create_host_group(handler, sync_manager):
    await handler._handle_create(_meta(), _host_group_payload())
    sync_manager.handle_host_group_create.assert_called_once()
    sync_manager.handle_group_create.assert_not_called()


async def test_handle_modify_host_group(handler, sync_manager):
    p = _host_group_payload()
    await handler._handle_modify(_meta(), p, p, has_moved=False)
    sync_manager.handle_host_group_modify.assert_called_once()
    sync_manager.handle_group_modify.assert_not_called()


async def test_handle_remove_host_group(handler, sync_manager):
    await handler._handle_remove(_meta(), _host_group_payload())
    sync_manager.handle_host_group_delete.assert_called_once()
    sync_manager.handle_group_delete.assert_not_called()


# ── Group moved to another school against real storage ───────────────────────


async def test_user_event_relinks_member_of_group_after_school_change(sqlite_engine) -> None:
    """A group whose school changed before the update kept its members linked to the old school."""
    handler = _db_handler(sqlite_engine)
    old_school = _school_payload()
    new_school = _school_payload()
    new_school["dn"] = "ou=otherschool,dc=test"
    new_school["properties"] |= {"name": "otherschool", "displayName": "otherschool Display"}
    for school in (old_school, new_school):
        await handler.handle_event(_school_event(None, school))
    user = _user_payload()
    user["properties"] |= {
        "school": ["testschool", "otherschool"],
        "ucsschoolRole": ["student:school:testschool", "student:school:otherschool"],
    }
    group = _group_payload()
    group["properties"]["users"] = [user["dn"]]
    group_event = _queue_event(body={"old": None, "new": group}, topic="groups/group")
    await handler.handle_event(group_event)
    await handler.handle_event(_queue_event(body={"old": None, "new": user}))

    linked_school = text(
        "SELECT school.name FROM group_member_association"
        " JOIN school_membership ON school_membership.id = school_membership_id"
        " JOIN school ON school.id = school_membership.school_id"
    )
    async with sqlite_engine.begin() as connection:
        await connection.execute(
            text('UPDATE "group" SET school_id = (SELECT id FROM school WHERE name = :name)'),
            {"name": "otherschool"},
        )
        assert (await connection.execute(linked_school)).scalars().all() == ["testschool"]

    modified = deepcopy(user)
    modified["properties"]["entryCSN"] = _LATER_CSN
    await handler.handle_event(_queue_event(body={"old": user, "new": modified}))

    async with sqlite_engine.connect() as connection:
        assert (await connection.execute(linked_school)).scalars().all() == ["otherschool"]


# ── Version guard against real storage ───────────────────────────────────────

Lastnames = Callable[[], Awaitable[dict[str, str]]]


def _csn(second: int) -> str:
    return f"202401010000{second:02d}.000000Z#000000#000#000000"


def _user_at(uid: str, second: int, lastname: str = "User") -> AttributeMapping:
    payload = _user_payload(uid)
    payload["properties"] |= {"entryCSN": _csn(second), "lastname": lastname}
    return payload


def _demoted(uid: str, second: int) -> AttributeMapping:
    payload = _user_at(uid, second)
    payload["properties"]["ucsschoolRole"] = []
    return payload


def _user_event(old: AttributeMapping | None, new: AttributeMapping | None) -> QueryEventObject:
    return _queue_event(body={"old": old, "new": new})


@pytest.fixture
async def users(sqlite_engine) -> tuple[KelvinConnectorEventHandler, Lastnames]:
    handler = _db_handler(sqlite_engine)
    assert await handler.handle_event(_school_event(None, _school_payload()))

    async def lastnames() -> dict[str, str]:
        async with sqlite_engine.connect() as connection:
            rows = await connection.execute(text('SELECT public_id, lastname FROM "user"'))
            return {str(uuid.UUID(str(public_id))): lastname for public_id, lastname in rows}

    return handler, lastnames


async def test_older_modify_after_newer_one_is_ignored(
    users: tuple[KelvinConnectorEventHandler, Lastnames],
) -> None:
    handler, lastnames = users
    uid = _uid()
    for queued in (
        _user_event(None, _user_at(uid, 1)),
        _user_event(_user_at(uid, 1), _user_at(uid, 3, "Three")),
        _user_event(_user_at(uid, 1), _user_at(uid, 2, "Two")),
    ):
        assert await handler.handle_event(queued)
    assert await lastnames() == {uid: "Three"}


@pytest.mark.parametrize("late_csn", [1, 2], ids=["earlier", "last-before-delete"])
@pytest.mark.parametrize("late_is_create", [False, True], ids=["modify", "create"])
async def test_late_event_after_delete_does_not_resurrect_the_user(
    users: tuple[KelvinConnectorEventHandler, Lastnames], late_csn: int, late_is_create: bool
) -> None:
    handler, lastnames = users
    uid = _uid()
    late_old = None if late_is_create else _user_at(uid, 1)
    for queued in (
        _user_event(None, _user_at(uid, 1)),
        _user_event(_user_at(uid, 2), None),
        _user_event(late_old, _user_at(uid, late_csn)),
    ):
        assert await handler.handle_event(queued)
    assert await lastnames() == {}


async def test_demoted_user_comes_back_with_a_school_role(
    users: tuple[KelvinConnectorEventHandler, Lastnames],
) -> None:
    handler, lastnames = users
    uid = _uid()
    assert await handler.handle_event(_user_event(None, _user_at(uid, 1)))
    assert await handler.handle_event(_user_event(_user_at(uid, 1), _demoted(uid, 2)))
    assert await lastnames() == {}

    assert await handler.handle_event(_user_event(_user_at(uid, 0), _user_at(uid, 1)))
    assert await lastnames() == {}

    assert await handler.handle_event(_user_event(_demoted(uid, 2), _user_at(uid, 3, "Promoted")))
    assert await lastnames() == {uid: "Promoted"}


async def test_user_stored_before_the_versions_is_updated_and_deleted(
    users: tuple[KelvinConnectorEventHandler, Lastnames], sqlite_engine
) -> None:
    handler, lastnames = users
    uid = _uid()
    assert await handler.handle_event(_user_event(None, _user_at(uid, 5)))
    async with sqlite_engine.begin() as connection:
        await connection.execute(text("DELETE FROM object_version"))

    assert await handler.handle_event(_user_event(_user_at(uid, 5), _user_at(uid, 6, "Six")))
    assert await lastnames() == {uid: "Six"}

    async with sqlite_engine.begin() as connection:
        await connection.execute(text("DELETE FROM object_version"))
    assert await handler.handle_event(_user_event(_user_at(uid, 6), None))
    assert await lastnames() == {}


async def test_user_removed_before_it_had_a_version_stays_removed(
    users: tuple[KelvinConnectorEventHandler, Lastnames], sqlite_engine
) -> None:
    handler, lastnames = users
    uid = _uid()
    assert await handler.handle_event(_user_event(None, _user_at(uid, 5)))
    async with sqlite_engine.begin() as connection:
        await connection.execute(text("DELETE FROM object_version"))

    manager = cast(SynchronizationManager, handler.synchronization_manager)
    await manager.remove_vanished_user(uuid.UUID(uid), "testuser")
    assert await handler.handle_event(_user_event(_user_at(uid, 5), _user_at(uid, 6, "Late")))
    assert await lastnames() == {}

    assert await handler.handle_event(_user_event(_user_at(uid, 6), None))
    async with sqlite_engine.connect() as connection:
        rows = await connection.execute(text("SELECT entry_csn, deleted FROM object_version"))
        assert rows.all() == [(_csn(6) + "~", True)]


async def test_delete_event_removes_a_user_written_through_kelvin_since(
    users: tuple[KelvinConnectorEventHandler, Lastnames],
) -> None:
    handler, lastnames = users
    uid = _uid()
    assert await handler.handle_event(_user_event(None, _user_at(uid, 1)))
    manager = cast(SynchronizationManager, handler.synchronization_manager)
    written = UserPayload.model_validate(_user_at(uid, 2, "Kelvin"))
    assert await manager.apply_user(written, create=False, direct=True)
    assert await lastnames() == {uid: "Kelvin"}

    assert await handler.handle_event(_user_event(_user_at(uid, 1), None))
    assert await lastnames() == {}


# ── UDM REST objects take the same path as events ────────────────────────────


async def _stored_demo_objects(
    school: AttributeMapping, student: AttributeMapping, school_class: AttributeMapping
) -> tuple:
    async with _memory_engine() as engine:
        manager = cast(SynchronizationManager, _db_handler(engine).synchronization_manager)
        school_payload = SchoolPayload.model_validate(school)
        assert await manager.apply_school(school_payload, create=True)
        group_payload = GroupPayload.model_validate(school_class)
        user_payload = UserPayload.model_validate(student)
        assert await manager.apply_group(group_payload, create=True)
        assert await manager.apply_user(user_payload, create=True)
        async with manager.storage_factory.session_scope() as storage:
            user = await storage.users.get(
                user_payload.properties.univentionObjectIdentifier, load=LoadSpec.from_model(User)
            )
            group = await storage.groups.get(
                group_payload.properties.univentionObjectIdentifier, load=LoadSpec.from_model(Group)
            )
            stored_school = await storage.schools.get(
                school_payload.properties.univentionObjectIdentifier
            )
    user_fields = (
        "name",
        "firstname",
        "lastname",
        "email",
        "active",
        "birthday",
        "expiration_date",
        "record_uid",
        "source_uid",
        "udm_properties",
    )
    return (
        {field: getattr(user, field) for field in user_fields},
        {
            membership.school.name: sorted(g.name for g in membership.groups)
            for membership in user.school_memberships.values()
        },
        {field: getattr(group, field) for field in ("name", "email", "description", "udm_properties")},
        {
            field: getattr(stored_school, field)
            for field in (
                "name",
                "display_name",
                "class_share_file_server",
                "home_share_file_server",
                "udm_properties",
            )
        },
    )


async def test_udm_rest_objects_are_stored_like_the_events_of_the_same_state() -> None:
    from_events = await _stored_demo_objects(
        udm_samples.SCHOOL_EVENT, udm_samples.STUDENT_EVENT, udm_samples.CLASS_EVENT
    )
    from_udm_rest = await _stored_demo_objects(
        udm_samples.SCHOOL_UDM_REST, udm_samples.STUDENT_UDM_REST, udm_samples.CLASS_UDM_REST
    )
    assert from_udm_rest == from_events
    assert from_events[1] == {"DEMOSCHOOL": ["DEMOSCHOOL-Democlass"]}


# ── KelvinConsumerModule delivery policy ──────────────────────────────────────


def _validation_error() -> ValidationError:
    try:
        UserProperties.model_validate({"univentionObjectIdentifier": "not-a-uuid"})
    except ValidationError as exc:
        return exc
    raise AssertionError("expected a ValidationError")


@pytest.fixture
def event_handler():
    h = AsyncMock()
    h.is_relevant.return_value = True
    h.handle_event.return_value = True
    return h


@pytest.fixture
def consumer(event_handler, tmp_path):
    consumer = KelvinConsumerModule(
        event_handler,
        session=MagicMock(),
        name="test-consumer",
        provisioning_url="https://provisioning.test",
        config_dir=str(tmp_path),
    )
    consumer._fetch_event = AsyncMock(return_value=_queue_event())
    consumer._acknowledge_event = AsyncMock()
    return consumer


async def test_consumer_acknowledges_successful_event(consumer):
    await consumer.process_one_event()
    consumer._acknowledge_event.assert_called_once()


async def test_consumer_acknowledges_irrelevant_event_without_handling(consumer, event_handler):
    event_handler.is_relevant.return_value = False
    await consumer.process_one_event()
    consumer._acknowledge_event.assert_called_once()
    event_handler.handle_event.assert_not_called()


async def test_consumer_does_nothing_on_long_polling_timeout(consumer, event_handler):
    consumer._fetch_event.return_value = None
    await consumer.process_one_event()
    event_handler.handle_event.assert_not_called()
    consumer._acknowledge_event.assert_not_called()


async def test_consumer_does_not_acknowledge_unhandled_event(consumer, event_handler):
    event_handler.handle_event.return_value = False
    await consumer.process_one_event()
    consumer._acknowledge_event.assert_not_called()


async def test_consumer_crashes_without_ack_while_deliveries_left(consumer, event_handler):
    """Transient failures get retried: the event is redelivered after restart."""
    event_handler.handle_event.side_effect = RuntimeError("boom")
    consumer._fetch_event.return_value = _queue_event(num_delivered=1)

    with pytest.raises(RuntimeError, match="boom"):
        await consumer.process_one_event()

    consumer._acknowledge_event.assert_not_called()


async def test_consumer_drops_event_after_delivery_budget_is_exhausted(consumer, event_handler):
    """A poison event is ejected: acknowledged so it is not redelivered, but
    the process still crashes to restart with a clean state."""
    event_handler.handle_event.side_effect = RuntimeError("boom")
    consumer._fetch_event.return_value = _queue_event(num_delivered=3)

    with pytest.raises(RuntimeError, match="boom"):
        await consumer.process_one_event()

    consumer._acknowledge_event.assert_called_once()


async def test_consumer_drops_malformed_event_without_crashing(consumer, event_handler):
    """Retrying cannot fix a malformed event and the handler never touched
    any state — acknowledge it and continue with the next event."""
    event_handler.handle_event.side_effect = _validation_error()
    consumer._fetch_event.return_value = _queue_event(num_delivered=1)

    await consumer.process_one_event()

    consumer._acknowledge_event.assert_called_once()


# ── Merged delete and re-create against real storage ─────────────────────────

SchoolIds = Callable[[], Awaitable[list[uuid.UUID]]]


@pytest.fixture
def storage(sqlite_engine) -> tuple[KelvinConnectorEventHandler, SchoolIds]:
    async def school_ids() -> list[uuid.UUID]:
        async with sqlite_engine.connect() as connection:
            rows = await connection.execute(text("SELECT public_id FROM school"))
            return [uuid.UUID(str(public_id)) for (public_id,) in rows]

    return _db_handler(sqlite_engine), school_ids


def _school_event(old: AttributeMapping | None, new: AttributeMapping) -> QueryEventObject:
    return _queue_event(body={"old": old, "new": new}, topic="container/ou")


async def test_merged_event_replaces_school(
    storage: tuple[KelvinConnectorEventHandler, SchoolIds],
) -> None:
    handler, school_ids = storage
    old_id, new_id = _uid(), _uid()
    await handler.handle_event(_school_event(None, _school_payload(old_id)))
    await handler.handle_event(_school_event(_school_payload(old_id), _school_payload(new_id)))
    assert await school_ids() == [uuid.UUID(new_id)]


@pytest.mark.parametrize("operation", ["create", "modify"])
async def test_a_stored_school_holding_the_name_of_another_school_is_removed(
    storage: tuple[KelvinConnectorEventHandler, SchoolIds], operation: str
) -> None:
    handler, school_ids = storage
    stale_id, new_id = _uid(), _uid()
    await handler.handle_event(_school_event(None, _school_payload(stale_id)))
    new = _school_payload(new_id)
    if operation == "modify":
        renamed = deepcopy(new)
        renamed["properties"]["name"] = "otherschool"
        await handler.handle_event(_school_event(None, renamed))
        new["properties"]["entryCSN"] = _LATER_CSN
    await handler.handle_event(_school_event(None if operation == "create" else new, new))
    assert await school_ids() == [uuid.UUID(new_id)]


async def test_merged_event_keeps_old_school_when_create_fails(
    storage: tuple[KelvinConnectorEventHandler, SchoolIds],
) -> None:
    handler, school_ids = storage
    old_id, new_id = _uid(), _uid()
    await handler.handle_event(_school_event(None, _school_payload(old_id)))
    replace = _school_event(_school_payload(old_id), _school_payload(new_id))
    with (
        patch.object(SynchronizationManager, "_handle_school_modify", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        await handler.handle_event(replace)
    assert await school_ids() == [uuid.UUID(old_id)]


def _named_user(name: str, role: str, **properties: object) -> AttributeMapping:
    user = _user_payload()
    user["dn"] = f"uid={name},cn=users,dc=test"
    user["properties"] |= {
        "username": name,
        "ucsschoolRecordUID": name,
        "ucsschoolRole": [f"{role}:school:testschool"],
        "mailPrimaryAddress": None,
        **properties,
    }
    return user


async def _send_with_reference(
    handler: KelvinConnectorEventHandler,
    operation: str,
    payload: AttributeMapping,
    reference: str,
    topic: str,
) -> None:
    """Send ``payload`` as a create, or as a modify of the object stored without ``reference``."""
    old = None
    if operation == "modify":
        old = deepcopy(payload)
        old["properties"][reference] = []
        await handler.handle_event(_queue_event(body={"old": None, "new": old}, topic=topic))
        payload = deepcopy(payload)
        payload["properties"]["entryCSN"] = _LATER_CSN
    await handler.handle_event(_queue_event(body={"old": old, "new": payload}, topic=topic))


async def _related_ids(
    handler: KelvinConnectorEventHandler, model: type[User | Group], public_id: str, relation: str
) -> set[str]:
    async with handler.synchronization_manager.storage_factory.transaction_scope() as session:
        manager = session.groups if model is Group else session.users
        stored = await manager.get(uuid.UUID(public_id), load=LoadSpec.from_model(model))
    return {str(related.public_id) for related in getattr(stored, relation)}


async def test_consumer_redelivers_user_whose_guardian_vanished_mid_sync(
    storage: tuple[KelvinConnectorEventHandler, SchoolIds], consumer
) -> None:
    """The guardian passes the pre-filter, then is deleted before the student is written."""
    handler, _ = storage
    await handler.handle_event(_school_event(None, _school_payload()))
    guardian = _named_user("guardian", "legal_guardian")
    await handler.handle_event(_queue_event(body={"old": None, "new": guardian}))
    student = _named_user("student", "student", ucsschoolLegalGuardian=[guardian["dn"]])
    consumer.handler = handler
    consumer._fetch_event.return_value = _queue_event(body={"old": {}, "new": student})
    fetch_users = SynchronizationManager._fetch_users_by_dns

    async def fetch_then_delete(self, dns, label, mapper, storage):
        users = await fetch_users(self, dns, label, mapper, storage)
        for user in users:
            await storage.users.delete(user.public_id)
        return users

    with (
        patch.object(SynchronizationManager, "_fetch_users_by_dns", fetch_then_delete),
        pytest.raises(ReferenceNotFound),
    ):
        await consumer.process_one_event()
    consumer._acknowledge_event.assert_not_called()

    storage_factory = handler.synchronization_manager.storage_factory
    async with storage_factory.transaction_scope() as session:
        await session.users.delete(uuid.UUID(guardian["properties"]["univentionObjectIdentifier"]))
    await consumer.process_one_event()

    consumer._acknowledge_event.assert_called_once()
    async with storage_factory.transaction_scope() as session:
        student_id = uuid.UUID(student["properties"]["univentionObjectIdentifier"])
        stored = await session.users.get(student_id, load=LoadSpec.from_model(User))
    assert stored.legal_guardians == set()


@pytest.mark.parametrize("operation", ["create", "modify"])
async def test_group_event_links_an_unknown_member_once_the_member_is_created(
    storage: tuple[KelvinConnectorEventHandler, SchoolIds], operation: str
) -> None:
    handler, _ = storage
    await handler.handle_event(_school_event(None, _school_payload()))
    group = _group_payload()
    student = _named_user("student", "student", groups=[])
    group["properties"]["users"] = [student["dn"]]
    group_id = group["properties"]["univentionObjectIdentifier"]

    await _send_with_reference(handler, operation, group, "users", "groups/group")
    assert await _related_ids(handler, Group, group_id, "members") == set()

    await handler.handle_event(_queue_event(body={"old": None, "new": student}))
    assert await _related_ids(handler, Group, group_id, "members") == {
        student["properties"]["univentionObjectIdentifier"]
    }


@pytest.mark.parametrize("operation", ["create", "modify"])
@pytest.mark.parametrize(
    "relation, reference",
    [("legal_guardians", "ucsschoolLegalGuardian"), ("legal_wards", "ucsschoolLegalWard")],
)
async def test_user_event_skips_unknown_legal_relative_until_the_relative_is_created(
    storage: tuple[KelvinConnectorEventHandler, SchoolIds],
    operation: str,
    relation: str,
    reference: str,
) -> None:
    handler, _ = storage
    await handler.handle_event(_school_event(None, _school_payload()))
    student = _named_user("student", "student")
    guardian = _named_user("guardian", "legal_guardian")
    student["properties"]["ucsschoolLegalGuardian"] = [guardian["dn"]]
    guardian["properties"]["ucsschoolLegalWard"] = [student["dn"]]
    first, second = (student, guardian) if relation == "legal_guardians" else (guardian, student)
    first_id = first["properties"]["univentionObjectIdentifier"]

    await _send_with_reference(handler, operation, first, reference, "users/user")
    assert await _related_ids(handler, User, first_id, relation) == set()

    await handler.handle_event(_queue_event(body={"old": None, "new": second}))
    assert await _related_ids(handler, User, first_id, relation) == {
        second["properties"]["univentionObjectIdentifier"]
    }


# ── Group-owned memberships against real storage ─────────────────────────────


async def _linked_dns(handler: KelvinConnectorEventHandler, group_id: str) -> set[str]:
    members = await _related_ids(handler, Group, group_id, "members")
    async with handler.synchronization_manager.storage_factory.transaction_scope() as session:
        mapper = sqlalchemy_mapper_factory(session)
        dns = await mapper.public_ids_to_dns(ObjectType.USER, [uuid.UUID(m) for m in members])
    return set(dns.values())


async def _waiting_dns(sqlite_engine) -> set[str]:
    async with sqlite_engine.connect() as connection:
        rows = await connection.execute(text("SELECT member_dn FROM pending_group_member"))
        return set(rows.scalars())


def _group_at(second: int, users: list[str]) -> AttributeMapping:
    group = _group_payload(_GROUP_ID)
    group["properties"] |= {"entryCSN": _csn(second), "users": users}
    return group


def _student_at(second: int, **properties: object) -> AttributeMapping:
    student = _named_user("student", "student", univentionObjectIdentifier=_STUDENT_ID, **properties)
    student["properties"]["entryCSN"] = _csn(second)
    return student


_GROUP_ID = _uid()
_STUDENT_ID = _uid()
_STUDENT_DN = "uid=student,cn=users,dc=test"


def _group_event(old: AttributeMapping | None, new: AttributeMapping) -> QueryEventObject:
    return _queue_event(body={"old": old, "new": new}, topic="groups/group")


async def test_user_events_do_not_change_the_links_of_a_group(
    users: tuple[KelvinConnectorEventHandler, Lastnames],
) -> None:
    handler, _ = users
    await handler.handle_event(_user_event(None, _student_at(1, groups=[])))
    await handler.handle_event(_group_event(None, _group_at(2, [_STUDENT_DN])))
    assert await _linked_dns(handler, _GROUP_ID) == {_STUDENT_DN}

    await handler.handle_event(_user_event(_student_at(1), _student_at(3, groups=[])))
    assert await _linked_dns(handler, _GROUP_ID) == {_STUDENT_DN}

    await handler.handle_event(_group_event(_group_at(2, []), _group_at(4, [])))
    group_dn = _group_payload()["dn"]
    await handler.handle_event(_user_event(_student_at(3), _student_at(5, groups=[group_dn])))
    assert await _linked_dns(handler, _GROUP_ID) == set()


async def test_a_user_that_loses_the_groups_school_waits_for_it_again(
    users: tuple[KelvinConnectorEventHandler, Lastnames], sqlite_engine
) -> None:
    handler, _ = users
    other_school = _school_payload()
    other_school["dn"] = "ou=otherschool,dc=test"
    other_school["properties"] |= {"name": "otherschool", "displayName": "otherschool Display"}
    await handler.handle_event(_school_event(None, other_school))
    in_both_schools = {
        "school": ["testschool", "otherschool"],
        "ucsschoolRole": ["student:school:testschool", "student:school:otherschool"],
    }
    in_other_school = {"school": ["otherschool"], "ucsschoolRole": ["student:school:otherschool"]}
    await handler.handle_event(_user_event(None, _student_at(1, **in_both_schools)))
    await handler.handle_event(_group_event(None, _group_at(2, [_STUDENT_DN])))
    assert await _linked_dns(handler, _GROUP_ID) == {_STUDENT_DN}

    await handler.handle_event(_user_event(_student_at(1), _student_at(3, **in_other_school)))
    assert await _linked_dns(handler, _GROUP_ID) == set()
    assert await _waiting_dns(sqlite_engine) == {_STUDENT_DN}

    await handler.handle_event(_user_event(_student_at(3), _student_at(4, **in_both_schools)))
    assert await _linked_dns(handler, _GROUP_ID) == {_STUDENT_DN}
    assert await _waiting_dns(sqlite_engine) == set()


async def test_a_member_waits_until_its_user_has_the_groups_school(
    users: tuple[KelvinConnectorEventHandler, Lastnames], sqlite_engine
) -> None:
    handler, _ = users
    other_school = _school_payload()
    other_school["dn"] = "ou=otherschool,dc=test"
    other_school["properties"] |= {"name": "otherschool", "displayName": "otherschool Display"}
    await handler.handle_event(_school_event(None, other_school))
    in_other_school = {"school": ["otherschool"], "ucsschoolRole": ["student:school:otherschool"]}
    await handler.handle_event(_user_event(None, _student_at(1, **in_other_school)))
    await handler.handle_event(_group_event(None, _group_at(2, [_STUDENT_DN])))
    assert await _linked_dns(handler, _GROUP_ID) == set()
    assert await _waiting_dns(sqlite_engine) == {_STUDENT_DN}

    await handler.handle_event(_user_event(_student_at(1), _student_at(3, **in_other_school)))
    assert await _waiting_dns(sqlite_engine) == {_STUDENT_DN}

    in_both_schools = {
        "school": ["testschool", "otherschool"],
        "ucsschoolRole": ["student:school:testschool", "student:school:otherschool"],
    }
    await handler.handle_event(_user_event(_student_at(3), _student_at(4, **in_both_schools)))
    assert await _linked_dns(handler, _GROUP_ID) == {_STUDENT_DN}
    assert await _waiting_dns(sqlite_engine) == set()


async def test_a_group_state_replaces_its_waiting_members(
    users: tuple[KelvinConnectorEventHandler, Lastnames], sqlite_engine
) -> None:
    handler, _ = users
    await handler.handle_event(_group_event(None, _group_at(1, [_STUDENT_DN])))
    assert await _waiting_dns(sqlite_engine) == {_STUDENT_DN}

    await handler.handle_event(_group_event(_group_at(1, []), _group_at(2, [])))
    assert await _waiting_dns(sqlite_engine) == set()

    await handler.handle_event(_user_event(None, _student_at(3)))
    assert await _linked_dns(handler, _GROUP_ID) == set()


async def test_a_re_promoted_user_gets_its_groups_back(
    users: tuple[KelvinConnectorEventHandler, Lastnames], sqlite_engine
) -> None:
    handler, _ = users
    await handler.handle_event(_user_event(None, _student_at(1)))
    await handler.handle_event(_group_event(None, _group_at(2, [_STUDENT_DN])))
    demoted = _student_at(3, ucsschoolRole=[])

    await handler.handle_event(_user_event(_student_at(1), demoted))
    assert await _waiting_dns(sqlite_engine) == {_STUDENT_DN}

    await handler.handle_event(_user_event(demoted, _student_at(4)))
    assert await _linked_dns(handler, _GROUP_ID) == {_STUDENT_DN}
    assert await _waiting_dns(sqlite_engine) == set()


async def test_deleting_a_school_deletes_the_groups_and_users_left_in_it(
    users: tuple[KelvinConnectorEventHandler, Lastnames], sqlite_engine
) -> None:
    handler, _ = users
    await handler.handle_event(_user_event(None, _student_at(1)))
    await handler.handle_event(_group_event(None, _group_at(2, [_STUDENT_DN])))
    async with sqlite_engine.connect() as connection:
        (school_id,) = (await connection.execute(text("SELECT public_id FROM school"))).one()
    school = _school_payload(str(uuid.UUID(str(school_id))))

    assert await handler.handle_event(
        _queue_event(body={"old": school, "new": None}, topic="container/ou")
    )

    async with sqlite_engine.connect() as connection:
        for table in ("school", '"group"', '"user"', "group_member_association"):
            assert (await connection.execute(text(f"SELECT count(*) FROM {table}"))).scalar() == 0


@pytest.mark.parametrize(
    "key",
    [{"username": "taken"}, {"mailPrimaryAddress": "taken@test"}, {"ucsschoolRecordUID": "taken"}],
    ids=["name", "email", "record_uid"],
)
@pytest.mark.parametrize("create", [True, False], ids=["create", "modify"])
async def test_a_stored_user_holding_a_key_of_another_user_is_removed(
    users: tuple[KelvinConnectorEventHandler, Lastnames], key: dict[str, str], create: bool
) -> None:
    handler, lastnames = users
    assert await handler.handle_event(
        _user_event(None, _named_user("gone", "student", lastname="Gone", **key))
    )
    new = _named_user("new", "student", lastname="New", entryCSN=_csn(2))
    new_with_key = deepcopy(new)
    new_with_key["properties"] |= {"entryCSN": _csn(3), **key}

    if create:
        assert await handler.handle_event(_user_event(None, new_with_key))
    else:
        assert await handler.handle_event(_user_event(None, new))
        assert await handler.handle_event(_user_event(new, new_with_key))

    assert await lastnames() == {new["properties"]["univentionObjectIdentifier"]: "New"}


@pytest.mark.parametrize("create", [True, False], ids=["create", "modify"])
async def test_a_stored_group_holding_the_name_of_another_group_is_removed(
    users: tuple[KelvinConnectorEventHandler, Lastnames], sqlite_engine, create: bool
) -> None:
    handler, _ = users
    assert await handler.handle_event(_group_event(None, _group_payload()))
    new = _group_payload()
    new["dn"] = "cn=other,cn=klassen,dc=test"
    new["properties"] |= {"name": "other", "entryCSN": _csn(2)}
    renamed = deepcopy(new)
    renamed["dn"] = _group_payload()["dn"]
    renamed["properties"] |= {"name": "testgroup", "entryCSN": _csn(3)}

    if create:
        assert await handler.handle_event(_group_event(None, renamed))
    else:
        assert await handler.handle_event(_group_event(None, new))
        assert await handler.handle_event(_group_event(new, renamed))

    async with sqlite_engine.connect() as connection:
        rows = (await connection.execute(text('SELECT public_id FROM "group"'))).scalars().all()
    assert [str(uuid.UUID(str(row))) for row in rows] == [
        new["properties"]["univentionObjectIdentifier"]
    ]


async def test_deleting_a_group_drops_its_waiting_members(
    users: tuple[KelvinConnectorEventHandler, Lastnames], sqlite_engine
) -> None:
    handler, _ = users
    await handler.handle_event(_group_event(None, _group_at(1, [_STUDENT_DN])))
    await handler.handle_event(
        _queue_event(body={"old": _group_at(2, []), "new": None}, topic="groups/group")
    )
    assert await _waiting_dns(sqlite_engine) == set()
