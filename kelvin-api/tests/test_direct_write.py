# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import logging
import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from kelvin_connector.models import UserPayload
from kelvin_connector.sync import SynchronizationManager
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool
from ucsschool_objects import LoadSpec, Role, User
from ucsschool_objects.core.adapters.sqlalchemy import (
    build_kelvin_storage_session_factory,
    sqlalchemy_mapper_factory,
)
from ucsschool_objects.database_models import Base

import ucsschool.kelvin.routers.v2.school as v2_school
import ucsschool.kelvin.routers.v2.school_class as v2_school_class
import ucsschool.kelvin.routers.v2.user as v2_user
import ucsschool.kelvin.routers.v2.workgroup as v2_workgroup
from ucsschool.kelvin.direct_write import DirectWriter, DirectWriteResult, udm_object_payload
from udm_rest_client import NoObject

BASE = "dc=ucsschool,dc=test"
SCHOOL_DN = f"ou=DEMOSCHOOL,{BASE}"
CLASS_DN = f"cn=DEMOSCHOOL-Democlass,cn=klassen,cn=schueler,cn=groups,ou=DEMOSCHOOL,{BASE}"
STUDENT_DN = f"uid=demo_student,cn=schueler,cn=users,ou=DEMOSCHOOL,{BASE}"
SCHOOL_ID = uuid.uuid4()
CLASS_ID = uuid.uuid4()
STUDENT_ID = uuid.uuid4()
CSN = "20261221125949.052762Z#000000#000#000000"
NEWER_CSN = "20261221130000.000000Z#000000#000#000000"


def _school(csn: str = CSN) -> SimpleNamespace:
    return SimpleNamespace(
        dn=SCHOOL_DN,
        position=BASE,
        options={},
        props={
            "name": "DEMOSCHOOL",
            "displayName": "Demo School",
            "univentionObjectIdentifier": str(SCHOOL_ID),
            "entryCSN": csn,
            "ucsschoolClassShareFileServer": None,
            "ucsschoolHomeShareFileServer": None,
        },
    )


def _school_class(csn: str = CSN) -> SimpleNamespace:
    return SimpleNamespace(
        dn=CLASS_DN,
        position=CLASS_DN.split(",", 1)[1],
        options={"posix": True, "samba": True},
        props={
            "name": "DEMOSCHOOL-Democlass",
            "description": None,
            "users": [],
            "mailAddress": None,
            "allowedEmailUsers": [],
            "allowedEmailGroups": [],
            "guardianMemberRoles": [],
            "univentionObjectIdentifier": str(CLASS_ID),
            "entryCSN": csn,
            "ucsschoolRole": ["school_class:school:DEMOSCHOOL"],
        },
    )


def _student(csn: str = CSN, lastname: str = "Student") -> SimpleNamespace:
    return SimpleNamespace(
        dn=STUDENT_DN,
        position=STUDENT_DN.split(",", 1)[1],
        options={"ucsschoolStudent": True},
        props={
            "username": "demo_student",
            "firstname": "Demo",
            "lastname": lastname,
            "disabled": False,
            "school": ["DEMOSCHOOL"],
            "groups": [CLASS_DN],
            "ucsschoolRole": ["student:school:DEMOSCHOOL"],
            "ucsschoolRecordUID": "demo_student",
            "ucsschoolSourceUID": "DEMOID",
            "univentionObjectIdentifier": str(STUDENT_ID),
            "entryCSN": csn,
        },
    )


OTHER_CLASS_DN = CLASS_DN.replace("Democlass", "Otherclass")
OTHER_CLASS_ID = uuid.uuid4()


def _other_class(csn: str = CSN) -> SimpleNamespace:
    other = _school_class(csn)
    other.dn = OTHER_CLASS_DN
    other.props = {
        **other.props,
        "name": "DEMOSCHOOL-Otherclass",
        "univentionObjectIdentifier": str(OTHER_CLASS_ID),
    }
    return other


def _members(group: SimpleNamespace, *dns: str) -> SimpleNamespace:
    group.props = {**group.props, "users": list(dns)}
    return group


class FakeUDM:
    """Answers GET by DN and the search by univentionObjectIdentifier from a dict of objects."""

    def __init__(self, *objects: SimpleNamespace) -> None:
        self.objects = {obj.dn: obj for obj in objects}
        self.fail = False

    def get(self, module: str) -> SimpleNamespace:
        return SimpleNamespace(get=self._get, search=self._search)

    async def _get(self, dn: str) -> SimpleNamespace:
        if self.fail:
            raise RuntimeError("UDM REST API unreachable")
        try:
            return self.objects[dn]
        except KeyError:
            raise NoObject(dn=dn) from None

    async def _search(self, filter_s: str) -> AsyncIterator[SimpleNamespace]:
        if self.fail:
            raise RuntimeError("UDM REST API unreachable")
        attr, value = filter_s.split("=", 1)
        assert attr == "univentionObjectIdentifier"
        for obj in self.objects.values():
            if obj.props["univentionObjectIdentifier"] == value:
                yield obj


@pytest.fixture
async def storage_factory() -> AsyncIterator[Any]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)

    def _enable_foreign_keys(connection: Any, _: Any) -> None:
        connection.execute("PRAGMA foreign_keys=ON")

    event.listen(engine.sync_engine, "connect", _enable_foreign_keys)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = build_kelvin_storage_session_factory(engine)
    async with factory.transaction_scope() as storage:
        await storage.roles.create(Role(name="school_class", display_name={}))
    yield factory
    await engine.dispose()


@pytest.fixture
def writer(storage_factory: Any) -> DirectWriter:
    return DirectWriter(
        storage_factory, SynchronizationManager(storage_factory, sqlalchemy_mapper_factory)
    )


@pytest.fixture
def udm() -> FakeUDM:
    return FakeUDM(_school(), _school_class(), _student())


async def _stored_user(storage_factory: Any) -> tuple[uuid.UUID, str] | None:
    async with storage_factory.session_scope() as storage:
        found = [
            (user.public_id, user.lastname)
            for user in await storage.users.search(None, load=LoadSpec.from_model(User))
        ]
    return found[0] if found else None


async def _version(storage_factory: Any, public_id: uuid.UUID) -> Any:
    async with storage_factory.session_scope() as storage:
        return await storage.versions.get(public_id)


async def _create_all(writer: DirectWriter, udm: Any) -> None:
    assert await writer.school_created(udm, dn=SCHOOL_DN) is DirectWriteResult.STORED
    assert (
        await writer.group_written(udm, dn=CLASS_DN, public_id=None, create=True)
        is DirectWriteResult.STORED
    )
    assert (
        await writer.user_written(udm, dn=STUDENT_DN, public_id=None, create=True)
        is DirectWriteResult.STORED
    )


def test_udm_object_payload_fills_in_the_envelope() -> None:
    payload = udm_object_payload(cast(Any, _school_class()), "groups/group")
    assert payload["id"] == "DEMOSCHOOL-Democlass"
    assert payload["objectType"] == "groups/group"
    assert payload["dn"] == CLASS_DN
    assert payload["properties"] == _school_class().props


async def test_created_objects_are_stored(writer: DirectWriter, udm: Any, storage_factory: Any) -> None:
    await _create_all(writer, udm)
    assert await _stored_user(storage_factory) == (STUDENT_ID, "Student")
    version = await _version(storage_factory, STUDENT_ID)
    assert (version.entry_csn, version.event_csn) == (CSN, None)
    assert await writer.find_user("demo_student") == STUDENT_ID
    assert await writer.find_user("DEMO_STUDENT") == STUDENT_ID
    assert await writer.find_group("DEMOSCHOOL-Democlass") == CLASS_ID
    assert await writer.find_user("nobody") is None


async def test_a_modification_is_found_by_its_identifier(
    writer: DirectWriter, udm: Any, storage_factory: Any
) -> None:
    await _create_all(writer, udm)
    renamed = _student(NEWER_CSN, lastname="Renamed")
    renamed.dn = STUDENT_DN.replace("demo_student", "demo_renamed")
    udm.objects = {renamed.dn: renamed}
    result = await writer.user_written(udm, dn="uid=stale", public_id=STUDENT_ID, create=False)
    assert result is DirectWriteResult.STORED
    assert await _stored_user(storage_factory) == (STUDENT_ID, "Renamed")


@pytest.mark.parametrize("public_id", [None, STUDENT_ID], ids=["by-dn", "by-identifier"])
async def test_a_modification_of_a_user_not_stored_yet_is_stored(
    writer: DirectWriter, udm: Any, storage_factory: Any, public_id: uuid.UUID | None
) -> None:
    assert await writer.school_created(udm, dn=SCHOOL_DN) is DirectWriteResult.STORED
    result = await writer.user_written(udm, dn=STUDENT_DN, public_id=public_id, create=False)
    assert result is DirectWriteResult.STORED
    assert await _stored_user(storage_factory) is not None


async def test_an_older_state_is_not_stored(
    writer: DirectWriter, udm: Any, storage_factory: Any
) -> None:
    udm.objects[STUDENT_DN] = _student(NEWER_CSN, lastname="Newer")
    await _create_all(writer, udm)
    udm.objects[STUDENT_DN] = _student(CSN, lastname="Older")
    result = await writer.user_written(udm, dn=STUDENT_DN, public_id=STUDENT_ID, create=False)
    assert result is DirectWriteResult.ALREADY_STORED
    assert await _stored_user(storage_factory) == (STUDENT_ID, "Newer")
    assert (await _version(storage_factory, STUDENT_ID)).entry_csn == NEWER_CSN


async def test_an_object_gone_from_udm_is_removed(
    writer: DirectWriter, udm: Any, storage_factory: Any
) -> None:
    await _create_all(writer, udm)
    del udm.objects[STUDENT_DN]
    result = await writer.user_written(udm, dn=STUDENT_DN, public_id=STUDENT_ID, create=False)
    assert result is DirectWriteResult.REMOVED
    assert await _stored_user(storage_factory) is None
    version = await _version(storage_factory, STUDENT_ID)
    assert version.deleted
    assert version.entry_csn == CSN


async def test_a_write_over_a_stale_object_with_its_name_stores_the_written_one(
    writer: DirectWriter, udm: Any, storage_factory: Any
) -> None:
    await _create_all(writer, udm)
    new_id = uuid.uuid4()
    recreated = _student(NEWER_CSN, "Recreated")
    recreated.props = {**recreated.props, "univentionObjectIdentifier": str(new_id)}
    udm.objects[STUDENT_DN] = recreated

    result = await writer.user_written(udm, dn=STUDENT_DN, public_id=STUDENT_ID, create=False)

    assert result is DirectWriteResult.STORED
    assert await _stored_user(storage_factory) == (new_id, "Recreated")
    assert (await _version(storage_factory, STUDENT_ID)).deleted


async def test_a_created_object_gone_from_udm_is_skipped(writer: DirectWriter, udm: Any) -> None:
    del udm.objects[SCHOOL_DN]
    assert await writer.school_created(udm, dn=SCHOOL_DN) is DirectWriteResult.SKIPPED


async def test_a_deletion_removes_the_object(
    writer: DirectWriter, udm: Any, storage_factory: Any
) -> None:
    await _create_all(writer, udm)
    assert await writer.user_deleted(STUDENT_ID, "demo_student") is DirectWriteResult.REMOVED
    assert await _stored_user(storage_factory) is None
    assert (await _version(storage_factory, STUDENT_ID)).deleted
    assert await writer.group_deleted(CLASS_ID, "DEMOSCHOOL-Democlass") is DirectWriteResult.REMOVED
    assert await writer.find_group("DEMOSCHOOL-Democlass") is None


async def test_a_deletion_keeps_out_the_queued_events_of_the_object(
    writer: DirectWriter, udm: Any, storage_factory: Any
) -> None:
    await _create_all(writer, udm)
    udm.objects[STUDENT_DN] = _student(NEWER_CSN, "Changed outside Kelvin")

    async def udm_delete() -> None:
        del udm.objects[STUDENT_DN]

    await writer.delete_user("user delete", udm, "demo_student", udm_delete)
    assert await _stored_user(storage_factory) is None

    queued = UserPayload.model_validate(udm_object_payload(cast(Any, _student(NEWER_CSN)), "users/user"))
    manager = SynchronizationManager(storage_factory, sqlalchemy_mapper_factory)
    assert await manager.apply_user(queued, create=True) is False
    assert await _stored_user(storage_factory) is None


async def test_a_deletion_without_the_version_from_udm_still_removes_the_object(
    writer: DirectWriter, udm: Any, storage_factory: Any, caplog: pytest.LogCaptureFixture
) -> None:
    await _create_all(writer, udm)
    udm.fail = True
    with caplog.at_level(logging.WARNING, logger="ucsschool.kelvin.direct_write"):
        await writer.delete_user("user delete", udm, "demo_student", AsyncMock())
    assert "Reading the version of users/user" in caplog.text
    assert await _stored_user(storage_factory) is None
    version = await _version(storage_factory, STUDENT_ID)
    assert (version.deleted, version.entry_csn) == (True, CSN)


async def test_a_deletion_of_an_unknown_object_is_skipped(writer: DirectWriter) -> None:
    assert await writer.user_deleted(None, "demo_student") is DirectWriteResult.SKIPPED


async def test_a_failing_udm_request_is_logged(
    writer: DirectWriter, udm: Any, caplog: pytest.LogCaptureFixture
) -> None:
    udm.fail = True
    with caplog.at_level(logging.WARNING, logger="ucsschool.kelvin.direct_write"):
        result = await writer.user_written(udm, dn=STUDENT_DN, public_id=STUDENT_ID, create=False)
    assert result is DirectWriteResult.FAILED
    assert "Storing users/user" in caplog.text


async def test_failing_database_writes_are_logged(udm: Any, caplog: pytest.LogCaptureFixture) -> None:
    manager = MagicMock()
    manager.apply_user = AsyncMock(side_effect=RuntimeError("database gone"))
    manager.remove_vanished_user = AsyncMock(side_effect=RuntimeError("database gone"))
    storage_factory = MagicMock()
    storage_factory.session_scope.side_effect = RuntimeError("database gone")
    failing = DirectWriter(storage_factory, manager)
    with caplog.at_level(logging.WARNING, logger="ucsschool.kelvin.direct_write"):
        assert (
            await failing.user_written(udm, dn=STUDENT_DN, public_id=None, create=True)
            is DirectWriteResult.FAILED
        )
        assert await failing.user_deleted(STUDENT_ID, "demo_student") is DirectWriteResult.FAILED
        assert (
            await failing.user_written(udm, dn=STUDENT_DN, public_id=STUDENT_ID, create=False)
            is DirectWriteResult.FAILED
        )
        assert await failing.find_user("demo_student") is None
    assert len(caplog.records) == 5
    assert "Reading the groups of user" in caplog.text


async def test_write_through_logs_the_timing(
    writer: DirectWriter, caplog: pytest.LogCaptureFixture
) -> None:
    find = AsyncMock(return_value=STUDENT_ID)
    udm_write = AsyncMock(return_value="response")
    direct_write = AsyncMock(return_value=DirectWriteResult.FAILED)
    with caplog.at_level(logging.INFO, logger="ucsschool.kelvin.direct_write"):
        result = await writer.write_through("user partial_update", find, udm_write, direct_write)
    assert result == "response"
    direct_write.assert_awaited_once_with("response", STUDENT_ID)
    (record,) = caplog.records
    fields = record.__dict__
    assert fields["operation"] == "user partial_update"
    assert fields["direct_write_result"] == "failed"
    assert fields["udm_write_ms"] >= 0
    assert fields["direct_write_ms"] >= 0


async def test_write_through_stores_nothing_if_the_udm_write_fails(writer: DirectWriter) -> None:
    udm_write = AsyncMock(side_effect=RuntimeError("409"))
    direct_write = AsyncMock()
    with pytest.raises(RuntimeError):
        await writer.write_through("user create", None, udm_write, direct_write)
    direct_write.assert_not_awaited()


# ── Group memberships ─────────────────────────────────────────────────────────


async def _linked_classes(storage_factory: Any) -> set[uuid.UUID]:
    async with storage_factory.session_scope() as storage:
        user = await storage.users.get(STUDENT_ID, load=LoadSpec.from_model(User))
    return {
        group.public_id for membership in user.school_memberships.values() for group in membership.groups
    }


async def test_a_user_write_stores_the_groups_it_joined_and_left(
    writer: DirectWriter, udm: Any, storage_factory: Any, caplog: pytest.LogCaptureFixture
) -> None:
    udm.objects[OTHER_CLASS_DN] = _other_class()
    assert await writer.school_created(udm, dn=SCHOOL_DN) is DirectWriteResult.STORED
    for dn in (CLASS_DN, OTHER_CLASS_DN):
        assert await writer.group_written(udm, dn=dn, public_id=None, create=True) is (
            DirectWriteResult.STORED
        )
    udm.objects[CLASS_DN] = _members(_school_class(NEWER_CSN), STUDENT_DN)
    result = await writer.user_written(udm, dn=STUDENT_DN, public_id=None, create=True)
    assert result is DirectWriteResult.STORED
    assert await _linked_classes(storage_factory) == {CLASS_ID}

    moved = _student()
    moved.props = {**moved.props, "groups": [OTHER_CLASS_DN]}
    udm.objects[STUDENT_DN] = moved
    udm.objects[CLASS_DN] = _school_class("20261221130001.000000Z#000000#000#000000")
    udm.objects[OTHER_CLASS_DN] = _members(_other_class(NEWER_CSN), STUDENT_DN)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="ucsschool.kelvin.direct_write"):
        result = await writer.user_written(udm, dn=STUDENT_DN, public_id=STUDENT_ID, create=False)

    assert result is DirectWriteResult.ALREADY_STORED
    assert await _linked_classes(storage_factory) == {OTHER_CLASS_ID}
    (record,) = [record for record in caplog.records if "groups_written" in record.__dict__]
    assert record.__dict__["groups_written"] == 2
    assert record.__dict__["groups_ms"] >= 0


async def test_a_user_write_without_membership_changes_writes_no_group(
    writer: DirectWriter, udm: Any, caplog: pytest.LogCaptureFixture
) -> None:
    udm.objects[CLASS_DN] = _members(_school_class(), STUDENT_DN)
    await _create_all(writer, udm)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="ucsschool.kelvin.direct_write"):
        result = await writer.user_written(udm, dn=STUDENT_DN, public_id=STUDENT_ID, create=False)
    assert result is DirectWriteResult.ALREADY_STORED
    assert not [record for record in caplog.records if "groups_written" in record.__dict__]


async def test_a_failing_group_lookup_leaves_the_groups_to_the_queue(
    storage_factory: Any, udm: Any, caplog: pytest.LogCaptureFixture
) -> None:
    def failing_mapper(_: Any) -> Any:
        raise RuntimeError("database gone")

    writer = DirectWriter(
        storage_factory,
        SynchronizationManager(storage_factory, sqlalchemy_mapper_factory),
        failing_mapper,
    )
    assert await writer.school_created(udm, dn=SCHOOL_DN) is DirectWriteResult.STORED
    with caplog.at_level(logging.WARNING, logger="ucsschool.kelvin.direct_write"):
        result = await writer.user_written(udm, dn=STUDENT_DN, public_id=None, create=True)
    assert result is DirectWriteResult.STORED
    assert "Looking up the groups" in caplog.text


# ── v2 route handlers ─────────────────────────────────────────────────────────


WRITTEN = SimpleNamespace(dn="cn=written")
UDM_ = object()
UPDATES = ("partial_update", "complete_update")
GROUP_ROUTERS = (v2_school_class, v2_workgroup)

ROUTE_CASES = [
    (
        v2_user,
        "create",
        ("request", "body", "logger", UDM_, "admin"),
        "user_written",
        call(UDM_, dn="cn=written", public_id=None, create=True),
    ),
    *[
        (
            v2_user,
            handler,
            ("demo_student", "body", "request", "logger", UDM_, "admin"),
            "user_written",
            call(UDM_, dn="cn=written", public_id=STUDENT_ID, create=False),
        )
        for handler in UPDATES
    ],
    (
        v2_user,
        "delete",
        ("demo_student", "request", UDM_, "admin"),
        "user_deleted",
        call(STUDENT_ID, "demo_student", CSN),
    ),
    *[
        case
        for module in GROUP_ROUTERS
        for case in [
            (
                module,
                "create",
                ("body", "request", UDM_, "logger", "admin"),
                "group_written",
                call(UDM_, dn="cn=written", public_id=None, create=True),
            ),
            *[
                (
                    module,
                    handler,
                    ("Democlass", "DEMOSCHOOL", "body", "request", UDM_, "logger", "admin"),
                    "group_written",
                    call(UDM_, dn="cn=written", public_id=CLASS_ID, create=False),
                )
                for handler in UPDATES
            ],
            (
                module,
                "delete",
                ("Democlass", "DEMOSCHOOL", "request", UDM_, "admin"),
                "group_deleted",
                call(CLASS_ID, "DEMOSCHOOL-Democlass", CSN),
            ),
        ]
    ],
    (
        v2_school,
        "school_create",
        ("body", "request", "tasks", None, UDM_, "logger", "admin"),
        "school_created",
        call(UDM_, dn="cn=written"),
    ),
]


@pytest.mark.parametrize(
    "module,handler,args,stored,expected",
    ROUTE_CASES,
    ids=[f"{case[0].__name__.rsplit('.', 1)[1]}-{case[1]}" for case in ROUTE_CASES],
)
async def test_route_handlers_store_the_result_of_the_v1_handler(
    monkeypatch: pytest.MonkeyPatch,
    writer: DirectWriter,
    module: Any,
    handler: str,
    args: tuple[Any, ...],
    stored: str,
    expected: Any,
) -> None:
    v1 = AsyncMock(return_value=WRITTEN)
    monkeypatch.setattr(module, f"v1_{handler}", v1)
    ids = {"demo_student": STUDENT_ID, "DEMOSCHOOL-Democlass": CLASS_ID}
    lookup = AsyncMock(side_effect=ids.get)
    monkeypatch.setattr(writer, "find_user", lookup)
    monkeypatch.setattr(writer, "find_group", lookup)
    monkeypatch.setattr(writer, "_entry_csn", AsyncMock(return_value=CSN))
    store = AsyncMock(return_value=DirectWriteResult.STORED)
    monkeypatch.setattr(writer, stored, store)

    assert await getattr(module, handler)(*args, writer) is WRITTEN
    v1.assert_awaited_once_with(*args)
    assert store.await_args_list == [expected]
