# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import re
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, cast, final
from uuid import UUID

from loguru import logger
from provisioning_consumer_lib.dn import DN
from pydantic import BaseModel
from typing_extensions import override
from ucsschool_objects import (
    UNLOADED,
    And,
    DNIDMapper,
    EntityNotFound,
    Filter,
    Group,
    KelvinStorageSession,
    KelvinStorageSessionFactory,
    LoadSpec,
    Manager,
    ObjectType,
    Operator,
    Or,
    Role,
    School,
    SchoolMembership,
    SearchQuery,
    UnloadedType,
    UnsetType,
    User,
    track_changes,
)

from kelvin_connector.consumer import HOST_GROUP_NAME_RE
from kelvin_connector.models import (
    DeletePayload,
    GroupCreateEvent,
    GroupDeleteEvent,
    GroupDemoteEvent,
    GroupModifyEvent,
    GroupPayload,
    GroupProperties,
    GuardianRole,
    HostGroupCreateEvent,
    HostGroupDeleteEvent,
    HostGroupModifyEvent,
    HostGroupPayload,
    SchoolCreateEvent,
    SchoolDeleteEvent,
    SchoolModifyEvent,
    SchoolPayload,
    SchoolProperties,
    UcsschoolRole,
    UserCreateEvent,
    UserDeleteEvent,
    UserDemoteEvent,
    UserModifyEvent,
    UserPayload,
    UserProperties,
    VersionedProperties,
)
from kelvin_connector.ports import DNIDMapperFactory, SynchronizationManagerProtocol

DEFAULT_NUBUS_SOURCE_UID = "nubus"

_NAME_ONLY = LoadSpec.from_attributes("name")
_MEMBERS_ONLY = LoadSpec.from_attributes("members")

# Replace reference collections atomically instead of diffing them
# element-wise: element-wise diffs can produce operations inside the
# referenced objects (e.g. /school_memberships/<id>/groups/0/roles),
# which the user manager rejects.
_USER_REPLACE_FIELDS = frozenset(
    {
        "legal_wards",
        "legal_guardians",
        "school_memberships/*/groups",
        "school_memberships/*/roles",
    }
)

# Never stored in the cache: large binary payloads and secrets.
_UDM_PROPERTIES_DENYLIST = frozenset({"jpegPhoto", "password"})

# The first ou= RDN of a DN, like ucs-school-lib's SchoolSearchBase.getOU.
_RE_SCHOOL_OU = re.compile(r"(?:^|,)ou=([^,]+)", re.IGNORECASE)


def _school_ou_from_dn(dn: str) -> str | None:
    """The school OU a DN resides in, or None for DNs outside any OU.

    The user's primary school is its LDAP position, not the first entry of
    the multi-valued ``school`` UDM property — that list is unordered.
    """
    match = _RE_SCHOOL_OU.search(dn)
    return match.group(1) if match else None


def _server_hostname(value: str | None) -> str | None:
    """Reduce a server reference to its hostname (leaf cn).

    UDM exposes the share file servers as DNs; the cache stores hostnames to
    match what the v1 API resolves via computer_dn2name. A value that is
    already a bare hostname (no DN syntax) is returned unchanged.
    """
    if not value:
        return None
    return DN(value).rdn[1] if "=" in value else value


def _udm_properties(properties: BaseModel) -> dict[str, object]:
    """The full UDM properties of an event as a JSON-safe dict.

    Stored verbatim (minus the denylist) instead of only the configured
    mapped properties: the API filters at read time, so changing the
    mapped-properties configuration does not require a resync.
    """
    serialized: dict[str, object] = properties.model_dump(mode="json")
    return {key: value for key, value in serialized.items() if key not in _UDM_PROPERTIES_DENYLIST}


# Groups the connector never syncs at the moment (see consumer._filter, which only accepts
# school_class / workgroup / host-group events): the per-OU "Domain Users"
# group, the OU role groups, and the cross-OU ouadmins groups. They never
# enter the DN→ID mapper, so a "not yet in mapper" miss is logged for each on
# every event unless they are skipped before the lookup. School classes,
# workgroups and host groups match none of these patterns.
_UNSYNCABLE_GROUP_CN_PREFIXES = (
    "Domain Users ",
    "schueler-",
    "lehrer-",
    "sorgeberechtigte-",
    "mitarbeiter-",
)


async def _lock_members(
    storage: KelvinStorageSession, dns: Iterable[str], public_ids: Iterable[UUID]
) -> None:
    # A group's members follow from its users' school memberships, and a user
    # links the groups waiting for it: each reads what the other writes.
    await storage.pending_group_members.lock(
        {dn.lower() for dn in dns} | {str(public_id) for public_id in public_ids}
    )


def _user_keys(props: UserProperties) -> tuple[Filter | And, ...]:
    keys: tuple[Filter | And, ...] = (
        Filter(field="name", op=Operator.EQ, value=props.username),
        And(
            clauses=(
                Filter(
                    field="record_uid", op=Operator.EQ, value=props.ucsschoolRecordUID or props.username
                ),
                Filter(
                    field="source_uid",
                    op=Operator.EQ,
                    value=props.ucsschoolSourceUID or DEFAULT_NUBUS_SOURCE_UID,
                ),
            )
        ),
    )
    if props.mailPrimaryAddress:
        keys += (Filter(field="email", op=Operator.EQ, value=props.mailPrimaryAddress),)
    return keys


def _group_keys(props: GroupProperties) -> tuple[Filter | And, ...]:
    keys: tuple[Filter | And, ...] = (Filter(field="name", op=Operator.EQ, value=props.name),)
    if props.mailAddress:
        keys += (Filter(field="email", op=Operator.EQ, value=props.mailAddress),)
    return keys


def _school_keys(props: SchoolProperties) -> tuple[Filter, ...]:
    return (Filter(field="name", op=Operator.EQ, value=props.name),)


def _is_unsyncable_group_dn(dn: str) -> bool:
    # ouadmins groups are keyed on their container (their leaf cn is
    # "admins-<OU>", which is not a reliable prefix).
    if ",cn=ouadmins," in dn.lower():
        return True
    try:
        parsed = DN(dn)
        cn = parsed.rdn[1]
        parent = parsed.parent
    except ValueError:
        return False  # unparseable DN: keep it, let the mapper decide
    # Domain Users and the OU role groups sit directly under the OU's
    # "cn=groups" container. School classes and workgroups are nested deeper
    # (under "cn=klassen" / "cn=schueler"), so also requiring the container
    # keeps a class/workgroup whose (relatively arbitrary) name happens to
    # start with one of these prefixes from being skipped.
    if parent is None:
        return False
    parent_attr, parent_value = parent.rdn
    if (parent_attr.lower(), parent_value.lower()) != ("cn", "groups"):
        return False
    return cn.startswith(_UNSYNCABLE_GROUP_CN_PREFIXES)


class SynchronizationException(Exception):
    pass


@final
class SynchronizationManager(SynchronizationManagerProtocol):
    def __init__(
        self,
        storage_factory: KelvinStorageSessionFactory,
        mapper_factory: DNIDMapperFactory,
    ) -> None:
        self.storage_factory = storage_factory
        self._mapper_factory = mapper_factory

    # ── Version guard ───────────────────────────────────────────────────────

    async def _claim(
        self,
        storage: KelvinStorageSession,
        kind: str,
        name: str,
        props: VersionedProperties,
        *,
        create: bool,
        direct: bool = False,
    ) -> bool:
        if await storage.versions.claim(
            props.univentionObjectIdentifier, props.entryCSN, create=create, direct=direct
        ):
            return True
        logger.log(
            "DEBUG" if direct else "INFO",
            "Not storing {} {} {!r}: the Kelvin Database holds this version, a later one, "
            + "or its deletion (public_id={}, entryCSN={})",
            "the state read back after a write of" if direct else "the outdated event for",
            kind,
            name,
            props.univentionObjectIdentifier,
            props.entryCSN,
        )
        return False

    async def _tombstone(
        self,
        storage: KelvinStorageSession,
        kind: str,
        name: str,
        props: VersionedProperties,
    ) -> bool:
        if await storage.versions.tombstone(props.univentionObjectIdentifier, props.entryCSN):
            return True
        logger.info(
            "Ignoring outdated delete event for {} {!r}: the Kelvin Database holds this deletion "
            + "or a later version (public_id={}, entryCSN={})",
            kind,
            name,
            props.univentionObjectIdentifier,
            props.entryCSN,
        )
        return False

    async def _delete(
        self,
        storage: KelvinStorageSession,
        objects: Manager[Any],
        kind: str,
        name: str,
        props: VersionedProperties,
    ) -> None:
        if await self._tombstone(storage, kind, name, props):
            await self._remove(objects, kind, name, props.univentionObjectIdentifier)

    async def _apply(
        self,
        kind: str,
        name: str,
        props: VersionedProperties,
        write: Callable[[KelvinStorageSession, DNIDMapper], Awaitable[None]],
        *,
        create: bool,
        direct: bool = False,
    ) -> bool:
        async with self.storage_factory.transaction_scope() as storage:
            if not await self._claim(storage, kind, name, props, create=create, direct=direct):
                return False
            await write(storage, self._mapper_factory(storage))
            return True

    async def _remove(self, manager: Manager[Any], kind: str, name: str, public_id: UUID) -> None:
        try:
            await manager.delete(public_id)
        except EntityNotFound:
            logger.info(
                "{} {!r} not in the Kelvin Database, nothing to delete (public_id={})",
                kind.capitalize(),
                name,
                public_id,
            )
            return
        logger.info("{} {!r} deleted (public_id={})", kind.capitalize(), name, public_id)

    async def _remove_key_holders(
        self,
        objects: Manager[Any],
        kind: str,
        name: str,
        public_id: UUID,
        keys: tuple[Filter | And, ...],
    ) -> None:
        # LDAP keeps these keys unique, so another object stored under one of
        # them is gone from LDAP, like one Kelvin created that was deleted
        # before the listener saw it, or renamed by an event still to come.
        # Its version stays, so that such an event stores it again.
        holders = await objects.search(SearchQuery(Or(clauses=keys)), load=_NAME_ONLY)
        for holder in holders:
            if holder.public_id == public_id:
                continue
            logger.warning(
                "Removing {} {!r} (public_id={}): {} {!r} (public_id={}) has its name, "
                + "email address or record UID in LDAP now",
                kind,
                holder.name,
                holder.public_id,
                kind,
                name,
                public_id,
            )
            await self._remove(objects, kind, holder.name, cast(UUID, holder.public_id))

    # ── Shared fetch helpers ────────────────────────────────────────────────

    async def _dns_to_known_ids(
        self,
        mapper: DNIDMapper,
        object_type: ObjectType,
        dns: list[str],
        log_label: str,
    ) -> list[str]:
        dn_to_id = await mapper.dns_to_public_ids(object_type, dns)
        missing_dns = [dn for dn in dns if dn not in dn_to_id]
        if missing_dns:
            logger.info(
                "{} of {} {}(s) not yet in mapper, skipping those references",
                len(missing_dns),
                len(dns),
                log_label,
            )
            for dn in missing_dns:
                logger.debug(
                    "{} DN {!r} not yet in mapper, skipping reference; "
                    + "the link is established when its own event arrives",
                    log_label,
                    dn,
                )
        return [str(uid) for uid in dn_to_id.values()]

    async def _fetch_users_by_dns(
        self,
        dns: list[str],
        label: str,
        mapper: DNIDMapper,
        storage: KelvinStorageSession,
    ) -> set[User]:
        known_ids = await self._dns_to_known_ids(mapper, ObjectType.USER, dns, label)
        if not known_ids:
            return set()
        users = set(
            await storage.users.search(
                SearchQuery(Filter(field="public_id", op=Operator.IN, value=known_ids))
            )
        )
        found_ids = {str(user.public_id) for user in users}
        missing_ids = sorted(set(known_ids) - found_ids)
        if missing_ids:
            logger.warning(
                "{} of {} {}(s) mapped but the user object is not in the Kelvin Database; "
                + "skipping: {}",
                len(missing_ids),
                len(known_ids),
                label,
                missing_ids,
            )
        return users

    async def _fetch_groups_by_dns(
        self,
        dns: list[str],
        label: str,
        mapper: DNIDMapper,
        storage: KelvinStorageSession,
    ) -> set[Group]:
        syncable_dns: list[str] = []
        for dn in dns:
            if _is_unsyncable_group_dn(dn):
                logger.trace("Skipping unsyncable {} reference {!r}", label, dn)
            else:
                syncable_dns.append(dn)
        known_ids = await self._dns_to_known_ids(mapper, ObjectType.GROUP, syncable_dns, label)
        if not known_ids:
            return set()
        groups = set(
            await storage.groups.search(
                SearchQuery(Filter(field="public_id", op=Operator.IN, value=known_ids))
            )
        )
        found_ids = {str(group.public_id) for group in groups}
        missing_ids = sorted(set(known_ids) - found_ids)
        if missing_ids:
            logger.warning(
                "{} of {} {}(s) mapped but the group object is not in the Kelvin Database; "
                + "skipping: {}",
                len(missing_ids),
                len(known_ids),
                label,
                missing_ids,
            )
        return groups

    async def _fetch_members_by_dns(
        self,
        dns: list[str],
        school: School,
        mapper: DNIDMapper,
        storage: KelvinStorageSession,
    ) -> tuple[set[User], list[str]]:
        """Fetch the members that hold a membership for the group's school, and the DNs of the others.

        A (user, school) membership row is created only by the user's own
        events, and a group event can list a member before that row exists,
        e.g. when the listener sends a class with its final members ahead of
        their users. Such a member waits in the pending group members until
        its user gets the membership.
        """
        dn_to_id = await mapper.dns_to_public_ids(ObjectType.USER, dns)
        members: set[User] = set()
        if dn_to_id:
            known_ids = [str(public_id) for public_id in dn_to_id.values()]
            members = set(
                await storage.users.search(
                    SearchQuery(
                        And(
                            clauses=(
                                Filter(field="public_id", op=Operator.IN, value=known_ids),
                                Filter(
                                    field="schools.public_id",
                                    op=Operator.EQ,
                                    value=str(school.public_id),
                                ),
                            )
                        )
                    ),
                    limit=len(known_ids),
                    load=_NAME_ONLY,
                )
            )
        found_ids = {member.public_id for member in members}
        waiting = [dn for dn in dns if dn_to_id.get(dn) not in found_ids]
        if waiting:
            logger.info(
                "{} of {} member(s) have no membership for school {!r} yet, "
                + "linking them when their users get it",
                len(waiting),
                len(dns),
                school.name,
            )
            for dn in waiting:
                logger.trace("Member {!r} waits for its membership in school {!r}", dn, school.name)
        return members, waiting

    async def _fetch_roles_by_names(
        self, role_names: set[str], storage: KelvinStorageSession
    ) -> set[Role]:
        if not role_names:
            return set()
        roles = set(
            await storage.roles.search(
                SearchQuery(
                    Or(
                        clauses=tuple(
                            Filter(field="name", op=Operator.EQ, value=name) for name in role_names
                        )
                    )
                )
            )
        )
        missing_names = sorted(role_names - {r.name for r in roles})
        if missing_names:
            logger.debug(
                "Role(s) {!r} not found in the Kelvin Database, skipping those references", missing_names
            )
        return roles

    async def _fetch_roles_by_entries(
        self, role_entries: list[UcsschoolRole], storage: KelvinStorageSession
    ) -> set[Role]:
        return await self._fetch_roles_by_names({r.role for r in role_entries}, storage)

    async def _fetch_roles_by_guardian_entries(
        self, guardian_roles: list[GuardianRole], storage: KelvinStorageSession
    ) -> set[Role]:
        return await self._fetch_roles_by_names({g.role_name for g in guardian_roles}, storage)

    async def _build_school_memberships(
        self,
        schools: list[School],
        groups: set[Group],
        roles: list[UcsschoolRole],
        storage: KelvinStorageSession,
        primary_school: str | None,
    ) -> dict[UUID, SchoolMembership]:
        """Build one membership per school, marking exactly one as primary.

        ``primary_school`` is the OU from the user's DN. When it matches none
        of the schools (e.g. the DN's OU was dropped as unknown), the first
        school is primary, as the only remaining order signal.
        """
        primary_id: UUID | UnsetType | None = None
        if primary_school:
            for school in schools:
                if school.name.lower() == primary_school.lower():
                    primary_id = school.public_id
                    break
        if primary_id is None and schools:
            primary_id = schools[0].public_id
            logger.debug(
                "No school matched the DN's primary OU {!r}; using {!r} as primary",
                primary_school,
                schools[0].name,
            )

        roles = [r for r in roles if r.context == "school"]
        all_role_names = {r.role for r in roles}
        roles_by_name: dict[str, Role] = {}
        if all_role_names:
            roles_by_name = {
                cast(str, r.name): r
                for r in await storage.roles.search(
                    SearchQuery(
                        Or(
                            clauses=tuple(
                                Filter(field="name", op=Operator.EQ, value=n) for n in all_role_names
                            )
                        )
                    )
                )
            }
        result: dict[UUID, SchoolMembership] = {}
        for school in schools:
            assert not isinstance(school.public_id, UnsetType)

            school_role_names = {r.role for r in roles if r.school == school.name}

            school_groups: set[Group] = set()
            for group in groups:
                assert not isinstance(group.school, UnloadedType)
                if group.school.public_id == school.public_id:
                    school_groups.add(group)

            result[school.public_id] = SchoolMembership(
                school,
                groups=school_groups,
                is_primary=(school.public_id == primary_id),
                roles={roles_by_name[n] for n in school_role_names if n in roles_by_name},
            )
        return result

    # ── User event handlers ─────────────────────────────────────────────────

    async def apply_user(self, payload: UserPayload, *, create: bool, direct: bool = False) -> bool:
        """Store the user's state if it is newer than the stored version, and return whether it was.

        Only ``create`` lets the state replace a deleted user: pass it only for
        a state that LDAP created, as a recycle-bin restore does. Pass ``direct``
        for a state read back from UDM after a write rather than delivered by an event.
        """
        props = payload.properties
        handle = self._handle_user_create if create else self._handle_user_modify
        return await self._apply(
            "user",
            props.username,
            props,
            lambda storage, mapper: handle(payload, storage, mapper),
            create=create,
            direct=direct,
        )

    async def demote_user(self, payload: DeletePayload) -> bool:
        """Remove a user that lost its school role, unless a newer version is stored.

        Unlike a delete it leaves no tombstone, so the user comes back with
        its next state that carries a school role, linked to the groups it had.
        """
        props = payload.properties
        public_id = props.univentionObjectIdentifier
        async with self.storage_factory.transaction_scope() as storage:
            if not await self._claim(storage, "user", props.username, props, create=False):
                return False
            await _lock_members(storage, [payload.dn], [public_id])
            await self._keep_links_waiting(payload.dn, public_id, storage)
            await self._remove(storage.users, "user", props.username, public_id)
            return True

    async def _keep_links_waiting(self, dn: str, public_id: UUID, storage: KelvinStorageSession) -> None:
        # Its groups still list the user in LDAP and send no event when it gets
        # its school role back, so its next state links them from here.
        try:
            user = await storage.users.get(
                public_id, load=LoadSpec.from_attributes("school_memberships")
            )
        except EntityNotFound:
            return
        group_ids = {
            cast(UUID, group.public_id)
            for membership in user.school_memberships.values()
            for group in membership.groups
        }
        await storage.pending_group_members.add(dn, group_ids)

    async def remove_vanished_user(
        self, public_id: UUID, name: str, entry_csn: str | None = None
    ) -> None:
        """Remove a user that is gone from UDM while its delete event is still to come.

        Pass the user's last ``entryCSN`` before its deletion if it is known,
        as Kelvin reads it before deleting a user: its tombstone keeps out every
        queued event of the user, a create too. Without it the version is only
        marked deleted, which keeps out the older modify events, and the
        delete event writes the tombstone.
        """
        await self._remove_vanished(lambda storage: storage.users, "user", public_id, name, entry_csn)

    async def _remove_vanished(
        self,
        objects: Callable[[KelvinStorageSession], Manager[Any]],
        kind: str,
        public_id: UUID,
        name: str,
        entry_csn: str | None,
    ) -> None:
        async with self.storage_factory.transaction_scope() as storage:
            if entry_csn is None:
                await storage.versions.mark_deleted(public_id)
            elif not await storage.versions.tombstone(public_id, entry_csn):
                logger.info(
                    "Not removing {} {!r}: the Kelvin Database holds its deletion or a later state "
                    + "(public_id={}, entryCSN={})",
                    kind,
                    name,
                    public_id,
                    entry_csn,
                )
                return
            await self._remove(objects(storage), kind, name, public_id)

    @override
    async def handle_user_create(self, event: UserCreateEvent) -> None:
        await self.apply_user(event.new, create=True)

    @override
    async def handle_user_modify(self, event: UserModifyEvent) -> None:
        await self.apply_user(event.new, create=False)

    @override
    async def handle_user_delete(self, event: UserDeleteEvent) -> None:
        props = event.old.properties
        async with self.storage_factory.transaction_scope() as storage:
            await self._delete(storage, storage.users, "user", props.username, props)

    @override
    async def handle_user_replace(self, delete: UserDeleteEvent, modify: UserModifyEvent) -> None:
        old = delete.old.properties
        new = modify.new.properties
        async with self.storage_factory.transaction_scope() as storage:
            deleted = await self._tombstone(storage, "user", old.username, old)
            # The new identifier is a new object, possibly one restored from the recycle bin.
            claimed = await self._claim(storage, "user", new.username, new, create=True)
            # Both users' locks in one go before the delete writes: locking
            # more after holding some could deadlock with a group event.
            await _lock_members(
                storage,
                [delete.old.dn, modify.new.dn],
                [old.univentionObjectIdentifier, new.univentionObjectIdentifier],
            )
            if deleted:
                await self._remove(storage.users, "user", old.username, old.univentionObjectIdentifier)
            if claimed:
                await self._handle_user_modify(modify.new, storage, self._mapper_factory(storage))

    @override
    async def handle_user_demote(self, event: UserDemoteEvent) -> None:
        await self.demote_user(event.new)

    async def _handle_user_create(
        self, payload: UserPayload, storage: KelvinStorageSession, mapper: DNIDMapper
    ) -> None:
        user_props = payload.properties
        await _lock_members(storage, [payload.dn], [user_props.univentionObjectIdentifier])
        logger.debug("User {!r} has school property: {!r}", user_props.username, user_props.school)
        if user_props.school:
            schools = list(
                await storage.schools.search(
                    SearchQuery(
                        Or(
                            clauses=tuple(
                                Filter(field="name", op=Operator.EQ, value=s) for s in user_props.school
                            )
                        )
                    )
                )
            )
        else:
            schools = []
        if not schools:
            logger.warning(
                "School(s) {!r} not found for user {!r}, not creating the user",
                user_props.school,
                user_props.username,
            )
            return
        logger.debug(
            "Found {} school(s) for user {!r}: {!r}",
            len(schools),
            user_props.username,
            [s.name for s in schools],
        )

        public_id = user_props.univentionObjectIdentifier
        try:
            # Load all fields: the object is the change-detection baseline, and
            # unloaded fields would diff as changed against the event values.
            current_user = await storage.users.get(public_id, load=LoadSpec.from_model(User))
        except EntityNotFound:
            current_user = None
        await self._remove_key_holders(
            storage.users, "user", user_props.username, public_id, _user_keys(user_props)
        )

        groups, waiting = await self._membership_groups(payload.dn, current_user, storage)
        school_memberships = await self._build_school_memberships(
            schools, groups, user_props.ucsschoolRole, storage, _school_ou_from_dn(payload.dn)
        )
        legal_wards = await self._fetch_users_by_dns(
            user_props.ucsschoolLegalWard, "Legal ward", mapper, storage
        )
        legal_guardians = await self._fetch_users_by_dns(
            user_props.ucsschoolLegalGuardian, "Legal guardian", mapper, storage
        )

        if current_user is None:
            await storage.users.create(
                User(
                    public_id=public_id,
                    name=user_props.username,
                    firstname=user_props.firstname,
                    lastname=user_props.lastname,
                    active=not user_props.disabled,
                    email=user_props.mailPrimaryAddress,
                    birthday=user_props.birthday,
                    expiration_date=user_props.userexpiry,
                    record_uid=user_props.ucsschoolRecordUID or user_props.username,
                    source_uid=user_props.ucsschoolSourceUID or DEFAULT_NUBUS_SOURCE_UID,
                    school_memberships=school_memberships,
                    legal_wards=legal_wards,
                    legal_guardians=legal_guardians,
                    udm_properties=_udm_properties(user_props),
                )
            )
            await mapper.set_mapping(ObjectType.USER, payload.dn, public_id)
            logger.info("User {!r} created (public_id={})", user_props.username, public_id)
            await self._update_waiting_groups(payload.dn, groups, waiting, school_memberships, storage)
        else:
            logger.info(
                "User {!r} already exists on create event, updating (public_id={})",
                user_props.username,
                public_id,
            )
            with track_changes(current_user, replace_fields=_USER_REPLACE_FIELDS) as tracker:
                self._apply_user_changes(
                    current_user,
                    user_props,
                    school_memberships,
                    legal_wards,
                    legal_guardians,
                )
            patch = tracker.patch
            if patch:
                await storage.users.modify(public_id, patch)
                logger.info(
                    "User {!r} modified from create event (public_id={})", user_props.username, public_id
                )
            else:
                logger.debug(
                    "No changes for user {!r} from create event (public_id={})",
                    user_props.username,
                    public_id,
                )
            await self._update_waiting_groups(payload.dn, groups, waiting, school_memberships, storage)

    async def _handle_user_modify(
        self, payload: UserPayload, storage: KelvinStorageSession, mapper: DNIDMapper
    ) -> None:
        user_props = payload.properties
        public_id = user_props.univentionObjectIdentifier
        logger.debug("Updating user {!r} (public_id={})", user_props.username, public_id)
        await _lock_members(storage, [payload.dn], [public_id])
        try:
            current_user = await storage.users.get(public_id, load=LoadSpec.from_model(User))
        except EntityNotFound:
            # The user's create event was lost or dropped — the modify event
            # carries the full desired state, so repair the gap by creating.
            logger.warning(
                "User {!r} not found on modify event, creating (public_id={})",
                user_props.username,
                public_id,
            )
            await self._handle_user_create(
                payload,
                storage,
                mapper,
            )
            return
        await self._remove_key_holders(
            storage.users, "user", user_props.username, public_id, _user_keys(user_props)
        )
        # A move/rename changes the dn but keeps the public_id — refresh the
        # mapping unconditionally so later events resolve the new dn.
        await mapper.set_mapping(ObjectType.USER, payload.dn, public_id)

        raw_schools = user_props.school
        if raw_schools:
            schools = list(
                await storage.schools.search(
                    SearchQuery(
                        Or(
                            clauses=tuple(
                                Filter(field="name", op=Operator.EQ, value=s) for s in raw_schools
                            )
                        )
                    )
                )
            )
        else:
            schools = []
        groups, waiting = await self._membership_groups(payload.dn, current_user, storage)
        school_memberships = await self._build_school_memberships(
            schools, groups, user_props.ucsschoolRole, storage, _school_ou_from_dn(payload.dn)
        )
        legal_wards = await self._fetch_users_by_dns(
            user_props.ucsschoolLegalWard, "Legal ward", mapper, storage
        )
        legal_guardians = await self._fetch_users_by_dns(
            user_props.ucsschoolLegalGuardian, "Legal guardian", mapper, storage
        )

        with track_changes(current_user, replace_fields=_USER_REPLACE_FIELDS) as tracker:
            self._apply_user_changes(
                current_user,
                user_props,
                school_memberships,
                legal_wards,
                legal_guardians,
            )
        patch = tracker.patch
        if patch:
            await storage.users.modify(public_id, patch)
            logger.info("User {!r} modified (public_id={})", user_props.username, public_id)
        else:
            logger.debug(
                "No changes for user {!r} (public_id={}), skipping modify",
                user_props.username,
                public_id,
            )
        await self._update_waiting_groups(payload.dn, groups, waiting, school_memberships, storage)

    async def _membership_groups(
        self, dn: str, current_user: User | None, storage: KelvinStorageSession
    ) -> tuple[set[Group], set[Group]]:
        """Return the groups to link the user to, and those of them that waited for the user.

        Group events alone decide a group's members: the user's own
        ``groups`` can be older than a group's stored state, e.g. after Kelvin
        wrote the group directly. So a user event keeps the stored links,
        adds the groups waiting for the user, and _build_school_memberships
        files each under its group's school.
        """
        group_ids: set[UUID] = set()
        if current_user is not None:
            for membership in current_user.school_memberships.values():
                group_ids.update(cast(UUID, group.public_id) for group in membership.groups)
        waiting_ids = await storage.pending_group_members.groups_waiting_for(dn)
        if not group_ids and not waiting_ids:
            return set(), set()
        groups = set(
            await storage.groups.search(
                SearchQuery(
                    Filter(
                        field="public_id",
                        op=Operator.IN,
                        value=[str(public_id) for public_id in group_ids | waiting_ids],
                    )
                )
            )
        )
        return groups, {group for group in groups if group.public_id in waiting_ids}

    async def _update_waiting_groups(
        self,
        dn: str,
        groups: set[Group],
        waiting: set[Group],
        school_memberships: dict[UUID, SchoolMembership],
        storage: KelvinStorageSession,
    ) -> None:
        linked: set[UUID] = set()
        unlinked: set[UUID] = set()
        for group in groups:
            assert not isinstance(group.school, UnloadedType)
            if group.school.public_id in school_memberships:
                if group in waiting:
                    linked.add(cast(UUID, group.public_id))
            elif group not in waiting:
                unlinked.add(cast(UUID, group.public_id))
        if linked:
            await storage.pending_group_members.remove(dn, linked)
            logger.info("Linked {!r} to {} group(s) that waited for it", dn, len(linked))
        if unlinked:
            # The user lost the groups' school, but the groups still list it
            # and send no event when it gets the school back.
            await storage.pending_group_members.add(dn, unlinked)
            logger.info("{!r} waits for its school again in {} group(s)", dn, len(unlinked))

    def _apply_user_changes(
        self,
        user: User,
        user_props: UserProperties,
        school_memberships: dict[UUID, SchoolMembership],
        legal_wards: set[User],
        legal_guardians: set[User],
    ) -> None:
        user.name = user_props.username
        user.firstname = user_props.firstname
        user.lastname = user_props.lastname
        user.active = not user_props.disabled
        user.email = user_props.mailPrimaryAddress
        user.birthday = user_props.birthday
        user.expiration_date = user_props.userexpiry
        user.record_uid = user_props.ucsschoolRecordUID or user_props.username
        user.source_uid = user_props.ucsschoolSourceUID or DEFAULT_NUBUS_SOURCE_UID
        user.school_memberships = school_memberships
        user.legal_wards = legal_wards
        user.legal_guardians = legal_guardians
        user.udm_properties = _udm_properties(user_props)

    # ── Group event handlers ────────────────────────────────────────────────

    async def apply_group(self, payload: GroupPayload, *, create: bool, direct: bool = False) -> bool:
        """Store the group's state if it is newer than the stored version, and return whether it was.

        Only ``create`` lets the state replace a deleted group: pass it only for
        a state that LDAP created, as a recycle-bin restore does. Pass ``direct``
        for a state read back from UDM after a write rather than delivered by an event.
        """
        props = payload.properties
        handle = self._handle_group_create if create else self._handle_group_modify
        return await self._apply(
            "group",
            props.name,
            props,
            lambda storage, mapper: handle(payload, storage, mapper),
            create=create,
            direct=direct,
        )

    async def demote_group(self, payload: DeletePayload) -> bool:
        """Remove a group that lost its school role, unless a newer version is stored.

        Unlike a delete it leaves no tombstone, so the group comes back with
        its next state that carries a school role.
        """
        props = payload.properties
        public_id = props.univentionObjectIdentifier
        async with self.storage_factory.transaction_scope() as storage:
            if not await self._claim(storage, "group", props.name, props, create=False):
                return False
            await self._remove(storage.groups, "group", props.name, public_id)
            return True

    async def remove_vanished_group(
        self, public_id: UUID, name: str, entry_csn: str | None = None
    ) -> None:
        """Remove a group that is gone from UDM, as remove_vanished_user does for users."""
        await self._remove_vanished(lambda storage: storage.groups, "group", public_id, name, entry_csn)

    @override
    async def handle_group_create(self, event: GroupCreateEvent) -> None:
        await self.apply_group(event.new, create=True)

    @override
    async def handle_group_modify(self, event: GroupModifyEvent) -> None:
        await self.apply_group(event.new, create=False)

    @override
    async def handle_group_delete(self, event: GroupDeleteEvent) -> None:
        props = event.old.properties
        async with self.storage_factory.transaction_scope() as storage:
            await self._delete(storage, storage.groups, "group", props.name, props)

    @override
    async def handle_group_replace(self, delete: GroupDeleteEvent, modify: GroupModifyEvent) -> None:
        old = delete.old.properties
        new = modify.new.properties
        async with self.storage_factory.transaction_scope() as storage:
            deleted = await self._tombstone(storage, "group", old.name, old)
            claimed = await self._claim(storage, "group", new.name, new, create=True)
            mapper = self._mapper_factory(storage)
            # Both groups' members in one go, as in handle_user_replace.
            old_dns, old_ids = await self._group_members(
                storage, mapper, old.univentionObjectIdentifier, []
            )
            new_dns, new_ids = await self._group_members(
                storage, mapper, new.univentionObjectIdentifier, new.users
            )
            await _lock_members(storage, [*old_dns, *new_dns], old_ids | new_ids)
            if deleted:
                await self._remove(storage.groups, "group", old.name, old.univentionObjectIdentifier)
            if claimed:
                await self._handle_group_modify(modify.new, storage, mapper)

    @override
    async def handle_group_demote(self, event: GroupDemoteEvent) -> None:
        await self.demote_group(event.new)

    async def _handle_group_create(
        self, payload: GroupPayload, storage: KelvinStorageSession, mapper: DNIDMapper
    ) -> None:
        group_props = payload.properties
        group_name = group_props.name
        school_name = (
            group_props.ucsschoolRole[0].school
            if group_props.ucsschoolRole
            else group_name.split("-")[0]
        )
        logger.debug("Looking up school {!r} for group {!r}", school_name, group_name)

        found_schools = list(
            await storage.schools.search(
                SearchQuery(Filter(field="name", op=Operator.EQ, value=school_name))
            )
        )
        if not found_schools:
            logger.warning(
                "School {!r} not found for group {!r}, dropping event",
                school_name,
                group_name,
            )
            return
        school = found_schools[0]
        public_id = group_props.univentionObjectIdentifier
        current_group = await self._lock_members_and_get_group(
            storage, mapper, public_id, group_props.users
        )

        allowed_email_senders_users = await self._fetch_users_by_dns(
            group_props.allowedEmailUsers, "Email sender user", mapper, storage
        )
        allowed_email_senders_groups = await self._fetch_groups_by_dns(
            group_props.allowedEmailGroups, "Email sender group", mapper, storage
        )
        members, waiting = await self._fetch_members_by_dns(group_props.users, school, mapper, storage)
        group_roles = await self._fetch_roles_by_entries(group_props.ucsschoolRole, storage)
        member_roles = await self._fetch_roles_by_guardian_entries(
            group_props.guardianMemberRoles, storage
        )

        await self._remove_key_holders(
            storage.groups, "group", group_name, public_id, _group_keys(group_props)
        )
        if current_group is None:
            logger.debug("Creating group {!r} (public_id={})", group_props.name, public_id)
            await storage.groups.create(
                Group(
                    public_id=public_id,
                    name=group_props.name,
                    display_name=group_props.name,
                    record_uid=group_props.name,
                    source_uid="kelvin-connector",
                    email=group_props.mailAddress,
                    school=school,
                    allowed_email_senders_users=allowed_email_senders_users,
                    allowed_email_senders_groups=allowed_email_senders_groups,
                    members=members,
                    # School classes and workgroups always have a share. v1
                    # has no read-time source for this and returns its model
                    # default (True); mirror that.
                    create_share=True,
                    roles=group_roles,
                    member_roles=member_roles,
                    description=group_props.description,
                    udm_properties=_udm_properties(group_props),
                )
            )
            await mapper.set_mapping(ObjectType.GROUP, payload.dn, public_id)
            logger.info("Group {!r} created (public_id={})", group_props.name, public_id)
        else:
            logger.info(
                "Group {!r} already exists on create event, updating (public_id={})",
                group_props.name,
                public_id,
            )
            with track_changes(
                current_group,
                replace_fields=frozenset(
                    {
                        "school",
                        "roles",
                        "allowed_email_senders_users",
                        "allowed_email_senders_groups",
                        "members",
                        "member_roles",
                    }
                ),
            ) as tracker:
                self._apply_group_changes(
                    current_group,
                    group_props,
                    school,
                    group_roles,
                    allowed_email_senders_users,
                    allowed_email_senders_groups,
                    members,
                    member_roles,
                )
            patch = tracker.patch
            if patch:
                await storage.groups.modify(public_id, patch)
                logger.info(
                    "Group {!r} modified from create event (public_id={})", group_props.name, public_id
                )
            else:
                logger.debug(
                    "No changes for group {!r} from create event (public_id={})",
                    group_props.name,
                    public_id,
                )
        await storage.pending_group_members.replace(public_id, waiting)

    async def _handle_group_modify(
        self, payload: GroupPayload, storage: KelvinStorageSession, mapper: DNIDMapper
    ) -> None:
        group_props = payload.properties
        public_id = group_props.univentionObjectIdentifier
        logger.debug("Updating group {!r} (public_id={})", group_props.name, public_id)
        current_group = await self._lock_members_and_get_group(
            storage, mapper, public_id, group_props.users
        )
        if current_group is None:
            # The group's create event was lost or dropped — the modify event
            # carries the full desired state, so repair the gap by creating.
            logger.warning(
                "Group {!r} not found on modify event, creating (public_id={})",
                group_props.name,
                public_id,
            )
            await self._handle_group_create(
                payload,
                storage,
                mapper,
            )
            return
        await self._remove_key_holders(
            storage.groups, "group", group_props.name, public_id, _group_keys(group_props)
        )
        # A move/rename changes the dn but keeps the public_id — refresh the
        # mapping unconditionally so later events resolve the new dn.
        await mapper.set_mapping(ObjectType.GROUP, payload.dn, public_id)

        school_name = (
            group_props.ucsschoolRole[0].school
            if group_props.ucsschoolRole
            else group_props.name.split("-")[0]
        )
        found = list(
            await storage.schools.search(
                SearchQuery(Filter(field="name", op=Operator.EQ, value=school_name))
            )
        )
        school: School | UnloadedType = found[0] if found else UNLOADED

        allowed_email_senders_users = await self._fetch_users_by_dns(
            group_props.allowedEmailUsers, "Email sender user", mapper, storage
        )
        allowed_email_senders_groups = await self._fetch_groups_by_dns(
            group_props.allowedEmailGroups, "Email sender group", mapper, storage
        )
        # When the event's school is not in the cache the group keeps its
        # stored school (see _apply_group_changes) — filter members against
        # the school the group will actually have.
        target_school = school if not isinstance(school, UnloadedType) else current_group.school
        members, waiting = await self._fetch_members_by_dns(
            group_props.users, target_school, mapper, storage
        )
        group_roles = await self._fetch_roles_by_entries(group_props.ucsschoolRole, storage)
        member_roles = await self._fetch_roles_by_guardian_entries(
            group_props.guardianMemberRoles, storage
        )

        with track_changes(
            current_group,
            replace_fields=frozenset(
                {
                    "school",
                    "roles",
                    "allowed_email_senders_users",
                    "allowed_email_senders_groups",
                    "members",
                    "member_roles",
                }
            ),
        ) as tracker:
            self._apply_group_changes(
                current_group,
                group_props,
                school,
                group_roles,
                allowed_email_senders_users,
                allowed_email_senders_groups,
                members,
                member_roles,
            )
        patch = tracker.patch
        if patch:
            await storage.groups.modify(public_id, patch)
            logger.info("Group {!r} modified (public_id={})", group_props.name, public_id)
        else:
            logger.debug(
                "No changes for group {!r} (public_id={}), skipping modify", group_props.name, public_id
            )
        await storage.pending_group_members.replace(public_id, waiting)

    async def _lock_members_and_get_group(
        self, storage: KelvinStorageSession, mapper: DNIDMapper, public_id: UUID, member_dns: list[str]
    ) -> Group | None:
        dns, public_ids = await self._group_members(storage, mapper, public_id, member_dns)
        await _lock_members(storage, dns, public_ids)
        try:
            return await storage.groups.get(public_id, load=LoadSpec.from_model(Group))
        except EntityNotFound:
            return None

    async def _group_members(
        self, storage: KelvinStorageSession, mapper: DNIDMapper, public_id: UUID, member_dns: list[str]
    ) -> tuple[list[str], set[UUID]]:
        # Every member the group lists, links or has waiting: only their user
        # events can change these while the group's version is claimed. A
        # member DN also counts by its user's identifier, as the user's own
        # event may already run under a new DN.
        try:
            linked = await storage.groups.get(public_id, load=_MEMBERS_ONLY)
        except EntityNotFound:
            public_ids: set[UUID] = set()
        else:
            public_ids = {cast(UUID, member.public_id) for member in linked.members}
        dns = [*member_dns, *await storage.pending_group_members.members_waiting_in(public_id)]
        if dns:
            public_ids.update((await mapper.dns_to_public_ids(ObjectType.USER, dns)).values())
        return dns, public_ids

    def _apply_group_changes(
        self,
        group: Group,
        group_props: GroupProperties,
        school: School | UnloadedType,
        group_roles: set[Role],
        allowed_email_senders_users: set[User],
        allowed_email_senders_groups: set[Group],
        members: set[User],
        member_roles: set[Role],
    ) -> None:
        group.name = group_props.name
        group.display_name = group_props.name
        group.record_uid = group_props.name
        if group_props.mailAddress is not None:
            group.email = group_props.mailAddress
        if school is not UNLOADED:
            group.school = school
        group.roles = group_roles
        group.allowed_email_senders_users = allowed_email_senders_users
        group.allowed_email_senders_groups = allowed_email_senders_groups
        group.members = members
        group.member_roles = member_roles
        group.create_share = True
        group.description = group_props.description
        group.udm_properties = _udm_properties(group_props)

    # ── School event handlers ───────────────────────────────────────────────

    async def apply_school(self, payload: SchoolPayload, *, create: bool, direct: bool = False) -> bool:
        """Store the school's state if it is newer than the stored version, and return whether it was.

        Only ``create`` lets the state replace a deleted school: pass it only for
        a state that LDAP created, as a recycle-bin restore does. Pass ``direct``
        for a state read back from UDM after a write rather than delivered by an event.
        """
        props = payload.properties
        handle = self._handle_school_create if create else self._handle_school_modify
        return await self._apply(
            "school",
            props.name,
            props,
            lambda storage, mapper: handle(payload, storage, mapper),
            create=create,
            direct=direct,
        )

    @override
    async def handle_school_create(self, event: SchoolCreateEvent) -> None:
        await self.apply_school(event.new, create=True)

    @override
    async def handle_school_modify(self, event: SchoolModifyEvent) -> None:
        await self.apply_school(event.new, create=False)

    @override
    async def handle_school_delete(self, event: SchoolDeleteEvent) -> None:
        props = event.old.properties
        async with self.storage_factory.transaction_scope() as storage:
            await self._delete(storage, storage.schools, "school", props.name, props)

    @override
    async def handle_school_replace(self, delete: SchoolDeleteEvent, modify: SchoolModifyEvent) -> None:
        old = delete.old.properties
        new = modify.new.properties
        async with self.storage_factory.transaction_scope() as storage:
            await self._delete(storage, storage.schools, "school", old.name, old)
            if await self._claim(storage, "school", new.name, new, create=True):
                await self._handle_school_modify(modify.new, storage, self._mapper_factory(storage))

    async def _handle_school_create(
        self, payload: SchoolPayload, storage: KelvinStorageSession, mapper: DNIDMapper
    ) -> None:
        school_props = payload.properties
        public_id = school_props.univentionObjectIdentifier
        school = School(
            public_id=public_id,
            name=school_props.name,
            display_name=school_props.displayName,
            record_uid=school_props.name,
            source_uid="kelvin-connector",
            # Servers are populated by the DC host group events, not the OU
            # event; start empty.
            educational_servers=set(),
            administrative_servers=set(),
            class_share_file_server=_server_hostname(school_props.ucsschoolClassShareFileServer),
            home_share_file_server=_server_hostname(school_props.ucsschoolHomeShareFileServer),
            udm_properties=_udm_properties(school_props),
        )
        await self._remove_key_holders(
            storage.schools, "school", school_props.name, public_id, _school_keys(school_props)
        )
        try:
            current_school = await storage.schools.get(public_id)
        except EntityNotFound:
            await storage.schools.create(school)
            await mapper.set_mapping(ObjectType.SCHOOL, payload.dn, public_id)
            logger.info("School {!r} created (public_id={})", school_props.name, public_id)
        else:
            school_props = payload.properties
            public_id = school_props.univentionObjectIdentifier
            logger.info(
                "School {!r} already exists on create event, updating (public_id={})",
                school_props.name,
                public_id,
            )
            with track_changes(current_school) as tracker:
                current_school.name = school_props.name
                current_school.display_name = school_props.displayName
                current_school.class_share_file_server = _server_hostname(
                    school_props.ucsschoolClassShareFileServer
                )
                current_school.home_share_file_server = _server_hostname(
                    school_props.ucsschoolHomeShareFileServer
                )
                current_school.udm_properties = _udm_properties(school_props)
            patch = tracker.patch
            if patch:
                await storage.schools.modify(public_id, patch)
                logger.info(
                    "School {!r} modified from create event (public_id={})", school_props.name, public_id
                )
            else:
                logger.debug(
                    "No changes for school {!r} from create event (public_id={})",
                    school_props.name,
                    public_id,
                )

    async def _handle_school_modify(
        self, payload: SchoolPayload, storage: KelvinStorageSession, mapper: DNIDMapper
    ) -> None:
        school_props = payload.properties
        public_id = school_props.univentionObjectIdentifier
        logger.debug("Updating school {!r} (public_id={})", school_props.name, public_id)
        try:
            current_school = await storage.schools.get(public_id)
        except EntityNotFound:
            # The school's create event was lost or dropped — the modify event
            # carries the full desired state, so repair the gap by creating.
            logger.warning(
                "School {!r} not found on modify event, creating (public_id={})",
                school_props.name,
                public_id,
            )
            await self._handle_school_create(
                payload,
                storage,
                mapper,
            )
            return
        await self._remove_key_holders(
            storage.schools, "school", school_props.name, public_id, _school_keys(school_props)
        )
        # A move/rename changes the dn but keeps the public_id — refresh the
        # mapping unconditionally so later events resolve the new dn.
        await mapper.set_mapping(ObjectType.SCHOOL, payload.dn, public_id)
        with track_changes(current_school) as tracker:
            current_school.name = school_props.name
            current_school.display_name = school_props.displayName
            current_school.class_share_file_server = _server_hostname(
                school_props.ucsschoolClassShareFileServer
            )
            current_school.home_share_file_server = _server_hostname(
                school_props.ucsschoolHomeShareFileServer
            )
            current_school.udm_properties = _udm_properties(school_props)
        patch = tracker.patch
        if patch:
            await storage.schools.modify(public_id, patch)
            logger.info("School {!r} modified (public_id={})", school_props.name, public_id)
        else:
            logger.debug(
                "No changes for school {!r} (public_id={}), skipping modify",
                school_props.name,
                public_id,
            )

    async def handle_host_group_create(self, event: HostGroupCreateEvent) -> None:
        await self._apply_host_group(event.new, create=True)

    async def handle_host_group_modify(self, event: HostGroupModifyEvent) -> None:
        await self._apply_host_group(event.new, create=False)

    async def _apply_host_group(self, payload: HostGroupPayload, *, create: bool) -> None:
        await self._apply(
            "host group",
            payload.properties.name,
            payload.properties,
            lambda storage, _: self._handle_host_group_change(payload, storage),
            create=create,
        )

    async def _handle_host_group_change(
        self, payload: HostGroupPayload, storage: KelvinStorageSession
    ) -> None:
        logger.debug(
            "Processing host group {!r} with {} host(s)",
            payload.properties.name,
            len(payload.properties.hosts),
        )
        # The host group lists its members by DN; the cache stores server
        # hostnames (the leaf cn), matching what the v1 API resolves via
        # computer_dn2name. Otherwise schools would expose raw DNs.
        hosts = {DN(host).rdn[1] for host in payload.properties.hosts}
        await self._set_school_servers(payload.properties.name, hosts, storage)

    async def _set_school_servers(
        self,
        group_name: str,
        hosts: set[str],
        storage: KelvinStorageSession,
    ) -> None:
        m = HOST_GROUP_NAME_RE.match(group_name)
        if m is None:
            raise SynchronizationException(f"Unexpected host group name {group_name!r}.")

        group_type = m.group(2)
        school_name = m.group(1)
        kind = "educational" if group_type == "Edukativnetz" else "administrative"

        schools = list(
            await storage.schools.search(
                SearchQuery(Filter(field="name", op=Operator.MATCHES_CI, value=school_name))
            )
        )
        if not schools:
            # Removing an OU changes its host groups after the school's delete
            # event. A redelivery can't help: the queue sends no later event first.
            logger.info(
                "School {!r} not in the Kelvin Database, ignoring host group {!r}",
                school_name,
                group_name,
            )
            return
        school = schools[0]
        if isinstance(school.public_id, UnsetType):
            raise ValueError(f"Unexpected UnsetType in {school}")

        logger.debug("Setting {} servers for school {!r} to {}", kind, school_name, sorted(hosts))
        with track_changes(school) as tracker:
            match group_type:
                case "Edukativnetz":
                    school.educational_servers = hosts
                case "Verwaltungsnetz":
                    school.administrative_servers = hosts
                case _:  # pragma: no cover
                    raise SynchronizationException("Unreachable code reached.")

        patch = tracker.patch
        if patch:
            await storage.schools.modify(school.public_id, patch)
            logger.info(
                "Updated {} servers for school {!r} (public_id={})", kind, school_name, school.public_id
            )
        else:
            logger.debug(
                "No changes for {} servers of school {!r} (public_id={}), skipping modify",
                kind,
                school_name,
                school.public_id,
            )

    async def handle_host_group_delete(self, event: HostGroupDeleteEvent) -> None:
        props = event.old.properties
        async with self.storage_factory.transaction_scope() as storage:
            if not await self._tombstone(storage, "host group", props.name, props):
                return
            # A deleted DC host group means the school no longer has those servers;
            # clear them so the cache does not keep stale entries (v1 reads the
            # group's members live and reports none once it is gone).
            await self._set_school_servers(props.name, set(), storage)
