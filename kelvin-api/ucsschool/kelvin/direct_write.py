# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import enum
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, TypeVar
from uuid import UUID

from kelvin_connector.models import GroupPayload, SchoolPayload, UserPayload
from kelvin_connector.ports import DNIDMapperFactory
from kelvin_connector.sync import SynchronizationManager
from ldap import explode_dn
from pydantic import BaseModel
from ucsschool_objects import (
    EntityNotFound,
    Filter,
    KelvinStorageSession,
    KelvinStorageSessionFactory,
    LoadSpec,
    Manager,
    ObjectType,
    Operator,
    SearchQuery,
    User,
)
from ucsschool_objects.core.adapters.sqlalchemy import sqlalchemy_mapper_factory

from udm_rest_client import UDM, NoObject, UdmObject

logger = logging.getLogger(__name__)


class _Written(Protocol):
    dn: str


T = TypeVar("T")
W = TypeVar("W", bound=_Written)
P = TypeVar("P", bound=BaseModel)

USERS_MODULE = "users/user"
GROUPS_MODULE = "groups/group"
SCHOOLS_MODULE = "container/ou"

_NAME_ONLY = LoadSpec.from_attributes("name")
_MEMBERSHIPS_ONLY = LoadSpec.from_attributes("school_memberships")


class DirectWriteResult(enum.StrEnum):
    STORED = "stored"
    ALREADY_STORED = "already stored"
    REMOVED = "removed"
    SKIPPED = "skipped"
    FAILED = "failed"


def udm_object_payload(obj: UdmObject, module: str) -> dict[str, object]:
    """The provisioning event shape of a UDM REST object.

    The properties are the same as in the events; only the identifiers of the
    envelope are missing from udm_rest_client objects.
    """
    return {
        "dn": obj.dn,
        "id": explode_dn(obj.dn, True)[0],
        "objectType": module,
        "position": obj.position,
        "options": obj.options,
        "properties": dict(obj.props.items()),
    }


class DirectWriter:
    """Stores the state of an object Kelvin has just written to UDM in the Kelvin DB.

    The queue would store the same state later; storing it right away lets a
    client read its own writes. Failures are logged and leave the DB to the
    queue, the client's write has succeeded already.
    """

    def __init__(
        self,
        storage_factory: KelvinStorageSessionFactory,
        manager: SynchronizationManager,
        mapper_factory: DNIDMapperFactory = sqlalchemy_mapper_factory,
    ) -> None:
        self._storage_factory = storage_factory
        self._manager = manager
        self._mapper_factory = mapper_factory

    async def find_user(self, name: str) -> UUID | None:
        return await self._find("user", name, lambda storage: storage.users)

    async def find_group(self, name: str) -> UUID | None:
        return await self._find("group", name, lambda storage: storage.groups)

    async def _find(
        self, kind: str, name: str, objects: Callable[[KelvinStorageSession], Manager[Any]]
    ) -> UUID | None:
        try:
            async with self._storage_factory.session_scope() as storage:
                found = await objects(storage).search(
                    SearchQuery(where=Filter(field="name", op=Operator.IN_CI, value=(name,))),
                    load=_NAME_ONLY,
                )
                # Case-insensitive like the v2 reads, which prefer the exact spelling.
                ids = [obj.public_id for obj in sorted(found, key=lambda obj: obj.name != name)]
        except Exception:
            logger.warning("Looking up %s %r in the Kelvin DB failed.", kind, name, exc_info=True)
            return None
        return ids[0] if ids else None

    async def user_written(
        self, udm: UDM, *, dn: str, public_id: UUID | None, create: bool
    ) -> DirectWriteResult:
        """Store the user, then the classes and workgroups it joined or left.

        Group events alone set the members, so the user's own state can't
        link it to a group. A membership change doesn't change the user's
        ``entryCSN`` either, so the groups are written even if the user's
        state is stored already.
        """
        linked_before = await self._linked_groups(public_id)

        async def memberships_written(user: UdmObject) -> None:
            await self._memberships_written(udm, user, linked_before)

        return await self._written(
            udm,
            USERS_MODULE,
            UserPayload,
            self._manager.apply_user,
            self._manager.remove_vanished_user,
            dn=dn,
            public_id=public_id,
            create=create,
            then=memberships_written,
        )

    async def _linked_groups(self, public_id: UUID | None) -> set[UUID]:
        if public_id is None:
            return set()
        try:
            async with self._storage_factory.session_scope() as storage:
                user: User = await storage.users.get(public_id, load=_MEMBERSHIPS_ONLY)
        except EntityNotFound:
            return set()
        except Exception:
            logger.warning(
                "Reading the groups of user %s from the Kelvin DB failed.", public_id, exc_info=True
            )
            return set()
        return {
            group.public_id
            for membership in user.school_memberships.values()
            for group in membership.groups
            if isinstance(group.public_id, UUID)
        }

    async def _memberships_written(self, udm: UDM, user: UdmObject, linked_before: set[UUID]) -> None:
        start = time.perf_counter()
        try:
            async with self._storage_factory.session_scope() as storage:
                linked_after = await self._mapper_factory(storage).dns_to_public_ids(
                    ObjectType.GROUP, list(user.props.get("groups") or [])
                )
        except Exception:
            logger.warning(
                "Looking up the groups of %r in the Kelvin DB failed, leaving them to the queue.",
                user.dn,
                exc_info=True,
            )
            return
        changed = linked_before ^ set(linked_after.values())
        results = [
            await self._written(
                udm,
                GROUPS_MODULE,
                GroupPayload,
                self._manager.apply_group,
                self._manager.remove_vanished_group,
                dn=None,
                public_id=group_id,
                create=False,
            )
            for group_id in sorted(changed)
        ]
        if not results:
            return
        groups_ms = (time.perf_counter() - start) * 1000
        logger.info(
            "%r: %d group(s) with changed membership written (%s), groups_ms=%.1f",
            user.dn,
            len(results),
            ", ".join(sorted(str(result) for result in results)),
            groups_ms,
            extra={"groups_written": len(results), "groups_ms": round(groups_ms, 1)},
        )

    async def group_written(
        self, udm: UDM, *, dn: str, public_id: UUID | None, create: bool
    ) -> DirectWriteResult:
        return await self._written(
            udm,
            GROUPS_MODULE,
            GroupPayload,
            self._manager.apply_group,
            self._manager.remove_vanished_group,
            dn=dn,
            public_id=public_id,
            create=create,
        )

    async def school_created(self, udm: UDM, *, dn: str) -> DirectWriteResult:
        return await self._written(
            udm,
            SCHOOLS_MODULE,
            SchoolPayload,
            self._manager.apply_school,
            None,
            dn=dn,
            public_id=None,
            create=True,
        )

    async def user_deleted(
        self, public_id: UUID | None, name: str, entry_csn: str | None = None
    ) -> DirectWriteResult:
        return await self._deleted(self._manager.remove_vanished_user, public_id, name, entry_csn)

    async def group_deleted(
        self, public_id: UUID | None, name: str, entry_csn: str | None = None
    ) -> DirectWriteResult:
        return await self._deleted(self._manager.remove_vanished_group, public_id, name, entry_csn)

    async def _deleted(
        self,
        remove: Callable[[UUID, str, str | None], Awaitable[None]],
        public_id: UUID | None,
        name: str,
        entry_csn: str | None,
    ) -> DirectWriteResult:
        if public_id is None:
            return DirectWriteResult.SKIPPED
        try:
            await remove(public_id, name, entry_csn)
        except Exception:
            logger.warning(
                "Removing %r (public_id=%s) from the Kelvin DB failed.", name, public_id, exc_info=True
            )
            return DirectWriteResult.FAILED
        return DirectWriteResult.REMOVED

    async def _written(
        self,
        udm: UDM,
        module: str,
        payload_model: type[P],
        apply: Callable[..., Awaitable[bool]],
        remove: Callable[[UUID, str], Awaitable[None]] | None,
        *,
        dn: str | None,
        public_id: UUID | None,
        create: bool,
        then: Callable[[UdmObject], Awaitable[None]] | None = None,
    ) -> DirectWriteResult:
        try:
            obj = await self._fetch(udm, module, dn=dn, public_id=public_id)
            if obj is None and public_id is not None and remove is not None:
                # The object the Kelvin DB holds under the name is gone from
                # UDM: removed by someone else right after the write, or a
                # stale one, which leaves the written object to be found by DN.
                await remove(public_id, dn or str(public_id))
                if dn is not None:
                    obj = await self._fetch(udm, module, dn=dn, public_id=None)
                if obj is None:
                    return DirectWriteResult.REMOVED
            if obj is None:
                return DirectWriteResult.SKIPPED
            payload = payload_model.model_validate(udm_object_payload(obj, module))
            stored = await apply(payload, create=create, direct=True)
        except Exception:
            logger.warning(
                "Storing %s %r (public_id=%s) in the Kelvin DB failed, leaving it to the queue.",
                module,
                dn,
                public_id,
                exc_info=True,
            )
            return DirectWriteResult.FAILED
        if then is not None:
            await then(obj)
        return DirectWriteResult.STORED if stored else DirectWriteResult.ALREADY_STORED

    @staticmethod
    async def _fetch(
        udm: UDM, module: str, *, dn: str | None, public_id: UUID | None
    ) -> UdmObject | None:
        if public_id is not None:
            async for obj in udm.get(module).search(f"univentionObjectIdentifier={public_id}"):
                return obj
            return None
        assert dn is not None
        try:
            return await udm.get(module).get(dn)
        except NoObject:
            return None

    async def write_user(
        self, operation: str, udm: UDM, name: str | None, udm_write: Callable[[], Awaitable[W]]
    ) -> W:
        return await self._write(operation, udm, name, udm_write, self.find_user, self.user_written)

    async def write_group(
        self, operation: str, udm: UDM, name: str | None, udm_write: Callable[[], Awaitable[W]]
    ) -> W:
        return await self._write(operation, udm, name, udm_write, self.find_group, self.group_written)

    async def _write(
        self,
        operation: str,
        udm: UDM,
        name: str | None,
        udm_write: Callable[[], Awaitable[W]],
        find: Callable[[str], Awaitable[UUID | None]],
        written: Callable[..., Awaitable[DirectWriteResult]],
    ) -> W:
        # Without a name it is a create: there is no stored object to find yet.
        return await self.write_through(
            operation,
            None if name is None else lambda: find(name),
            udm_write,
            lambda result, public_id: written(
                udm, dn=result.dn, public_id=public_id, create=name is None
            ),
        )

    async def delete_user(
        self, operation: str, udm: UDM, name: str, udm_write: Callable[[], Awaitable[T]]
    ) -> T:
        return await self._delete(
            operation, udm, USERS_MODULE, name, udm_write, self.find_user, self.user_deleted
        )

    async def delete_group(
        self, operation: str, udm: UDM, name: str, udm_write: Callable[[], Awaitable[T]]
    ) -> T:
        return await self._delete(
            operation, udm, GROUPS_MODULE, name, udm_write, self.find_group, self.group_deleted
        )

    async def _delete(
        self,
        operation: str,
        udm: UDM,
        module: str,
        name: str,
        udm_write: Callable[[], Awaitable[T]],
        find: Callable[[str], Awaitable[UUID | None]],
        deleted: Callable[[UUID | None, str, str | None], Awaitable[DirectWriteResult]],
    ) -> T:
        entry_csn: str | None = None

        async def find_with_version() -> UUID | None:
            nonlocal entry_csn
            public_id = await find(name)
            if public_id is not None:
                entry_csn = await self._entry_csn(udm, module, public_id)
            return public_id

        return await self.write_through(
            operation,
            find_with_version,
            udm_write,
            lambda _, public_id: deleted(public_id, name, entry_csn),
        )

    @staticmethod
    async def _entry_csn(udm: UDM, module: str, public_id: UUID) -> str | None:
        try:
            async for obj in udm.get(module).search(f"univentionObjectIdentifier={public_id}"):
                return obj.props.get("entryCSN")
        except Exception:
            logger.warning(
                "Reading the version of %s %s from UDM failed.", module, public_id, exc_info=True
            )
        return None

    async def write_through(
        self,
        operation: str,
        find: Callable[[], Awaitable[UUID | None]] | None,
        udm_write: Callable[[], Awaitable[T]],
        direct_write: Callable[[T, UUID | None], Awaitable[DirectWriteResult]],
    ) -> T:
        """Run a v1 write handler, then store its result, and log how long each part took."""
        start = time.perf_counter()
        public_id = await find() if find else None
        found = time.perf_counter()
        result = await udm_write()
        written = time.perf_counter()
        outcome = await direct_write(result, public_id)
        end = time.perf_counter()
        udm_write_ms = (written - found) * 1000
        direct_write_ms = (found - start + end - written) * 1000
        logger.info(
            "%s: direct write %s, udm_write_ms=%.1f direct_write_ms=%.1f",
            operation,
            outcome,
            udm_write_ms,
            direct_write_ms,
            extra={
                "operation": operation,
                "direct_write_result": str(outcome),
                "udm_write_ms": round(udm_write_ms, 1),
                "direct_write_ms": round(direct_write_ms, 1),
            },
        )
        return result
