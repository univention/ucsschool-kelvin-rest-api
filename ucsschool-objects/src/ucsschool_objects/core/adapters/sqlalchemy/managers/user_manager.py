# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, cast
from uuid import UUID

from sqlalchemy import Select, delete, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import selectinload

from ucsschool_objects.core.adapters.sqlalchemy.managers._shared import (
    PublicIdInput,
    apply_patch,
    fetch_one_by_public_id,
    load_requested_scalar_attributes,
    role_scalar_columns,
    school_scalar_columns,
    sync_collection,
)
from ucsschool_objects.core.adapters.sqlalchemy.mappers.to_domain import (
    ConversionCache,
    to_user,
    user_from_patch,
)
from ucsschool_objects.core.adapters.sqlalchemy.mappers.to_orm import (
    resolve_user_create_relations,
    to_user_model,
)
from ucsschool_objects.core.adapters.sqlalchemy.query_filter import (
    AnyContext,
    apply_search_query,
    apply_sort,
)
from ucsschool_objects.core.adapters.sqlalchemy.query_schema import (
    ComputedField,
    FieldColumn,
    JoinSpec,
    JoinType,
    compose_field_map,
    get_exposed_fields,
)
from ucsschool_objects.core.domain.errors import EntityNotFound, UnsupportedOperation
from ucsschool_objects.core.domain.json import PatchDict, to_json
from ucsschool_objects.core.domain.load_spec import LoadSpec
from ucsschool_objects.core.domain.models import User
from ucsschool_objects.core.domain.ports.manager import JSONPathOperation, Manager
from ucsschool_objects.core.domain.query import FilterScalarValue, SearchQuery, SortSpec
from ucsschool_objects.core.domain.validators import UserValidator
from ucsschool_objects.database_models import (
    Group as GroupModel,
    GroupMemberAssociation,
    Role as RoleModel,
    School as SchoolModel,
    SchoolMembership,
    SchoolMembershipRoleAssociation,
    User as UserModel,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm.attributes import InstrumentedAttribute

    from ucsschool_objects.core.adapters.sqlalchemy.query_schema import ModelClass


async def _create_membership(
    session: AsyncSession,
    model: UserModel,
    school_uuid: UUID,
    patched_membership: PatchDict,
) -> SchoolMembership:
    school_model = await fetch_one_by_public_id(session, SchoolModel, school_uuid, SchoolModel.__name__)
    orm_membership = SchoolMembership(
        school=school_model,
        is_primary=cast(bool, patched_membership.get("is_primary", False)),
    )
    # Initialise the lazy="raise" collections while the object is still
    # transient — once appended (and thus pending), assigning them would
    # trigger a load of the current value and raise.
    orm_membership.groups = []
    orm_membership.roles = []
    model.school_memberships.append(orm_membership)
    return orm_membership


async def _sync_membership_links(
    session: AsyncSession,
    orm_membership: SchoolMembership,
    current_membership: PatchDict,
    patched_membership: PatchDict,
) -> None:
    await sync_collection(
        session,
        cast(list[PublicIdInput], patched_membership.get("groups", [])),
        cast(list[PublicIdInput], current_membership.get("groups", [])),
        GroupModel,
        lambda values: setattr(orm_membership, "groups", values),
    )
    await sync_collection(
        session,
        cast(list[PublicIdInput], patched_membership.get("roles", [])),
        cast(list[PublicIdInput], current_membership.get("roles", [])),
        RoleModel,
        lambda values: setattr(orm_membership, "roles", values),
    )


async def _apply_membership_relation_changes(
    model: UserModel,
    current_memberships: PatchDict,
    patched_memberships: PatchDict,
    session: AsyncSession,
) -> None:
    memberships_by_school = {m.school.public_id: m for m in model.school_memberships}

    # Release the primary slot first: the unique primary_user_constraint is
    # checked per statement, and within one flush the unit of work emits
    # inserts and updates before deletes. Promoting a membership while the
    # old holder is only demoted or deleted later in the same flush would
    # violate the constraint, so apply removals and demotions and flush
    # before creating or promoting memberships.
    removed_school_uuids = {UUID(key) for key in current_memberships} - {
        UUID(key) for key in patched_memberships
    }
    for removed_school_uuid in removed_school_uuids:
        removed_membership = memberships_by_school.pop(removed_school_uuid)
        model.school_memberships.remove(removed_membership)
        await session.delete(removed_membership)

    demoted = False
    for school_uuid_str, patched_m in patched_memberships.items():
        patched_membership = cast(PatchDict, patched_m)
        kept_membership = memberships_by_school.get(UUID(school_uuid_str))
        if (
            kept_membership is not None
            and kept_membership.is_primary
            and not cast(bool, patched_membership.get("is_primary", True))
        ):
            kept_membership.is_primary = False
            demoted = True
    if removed_school_uuids or demoted:
        await session.flush()

    for school_uuid_str, patched_m in patched_memberships.items():
        patched_membership = cast(PatchDict, patched_m)
        school_uuid = UUID(school_uuid_str)
        orm_membership = memberships_by_school.get(school_uuid)
        if orm_membership is None:
            orm_membership = await _create_membership(session, model, school_uuid, patched_membership)
        else:
            orm_membership.is_primary = cast(
                bool, patched_membership.get("is_primary", orm_membership.is_primary)
            )
        await _sync_membership_links(
            session,
            orm_membership,
            cast(PatchDict, current_memberships.get(school_uuid_str, {})),
            patched_membership,
        )


async def _apply_user_patch(
    model: UserModel,
    patched: PatchDict,
    current: PatchDict,
    session: AsyncSession,
    operations: Sequence[JSONPathOperation],
) -> None:
    modifies_memberships, modifies_guardians, modifies_wards = _check_modify_operations(operations)
    model.record_uid = cast(str, patched["record_uid"])
    model.source_uid = cast(str, patched["source_uid"])
    model.name = cast(str, patched["name"])
    model.firstname = cast(str, patched["firstname"])
    model.lastname = cast(str, patched["lastname"])
    model.email = cast(str | None, patched["email"])
    model.active = cast(bool, patched["active"])
    birthday_val = patched["birthday"]
    model.birthday = date.fromisoformat(cast(str, birthday_val)) if birthday_val is not None else None
    exp_val = patched["expiration_date"]
    model.expiration_date = date.fromisoformat(cast(str, exp_val)) if exp_val is not None else None
    model.udm_properties = cast("dict[str, object]", patched["udm_properties"])

    if modifies_memberships:
        await _apply_membership_relation_changes(
            model,
            cast(PatchDict, current.get("school_memberships", {})),
            cast(PatchDict, patched.get("school_memberships", {})),
            session,
        )
    if modifies_guardians:
        await sync_collection(
            session,
            cast(list[PublicIdInput], patched.get("legal_guardians", [])),
            cast(list[PublicIdInput], current.get("legal_guardians", [])),
            UserModel,
            lambda values: setattr(model, "legal_guardians", values),
        )
    if modifies_wards:
        await sync_collection(
            session,
            cast(list[PublicIdInput], patched.get("legal_wards", [])),
            cast(list[PublicIdInput], current.get("legal_wards", [])),
            UserModel,
            lambda values: setattr(model, "legal_wards", values),
        )


def _includes_user_memberships(load: LoadSpec) -> bool:
    return any(
        load.includes(attribute)
        for attribute in ("school_memberships", "primary_school", "groups", "roles")
    )


def _group_scalar_columns() -> tuple[InstrumentedAttribute[object], ...]:
    return (
        GroupModel.record_uid,
        GroupModel.source_uid,
        GroupModel.name,
        GroupModel.display_name,
        GroupModel.has_share,
        GroupModel.email,
    )


def _user_scalar_columns() -> tuple[InstrumentedAttribute[object], ...]:
    return (
        UserModel.record_uid,
        UserModel.source_uid,
        UserModel.name,
        UserModel.firstname,
        UserModel.lastname,
        UserModel.email,
        UserModel.birthday,
        UserModel.expiration_date,
        UserModel.active,
    )


def _with_user_related_load_options(stmt: Select[UserModel], load: LoadSpec) -> Select[UserModel]:
    if _includes_user_memberships(load):
        membership_loader = selectinload(UserModel.school_memberships)
        stmt = stmt.options(membership_loader.load_only(SchoolMembership.is_primary))
        stmt = stmt.options(
            membership_loader.selectinload(SchoolMembership.school).load_only(
                SchoolModel.public_id,
                *school_scalar_columns(),
            )
        )
        stmt = stmt.options(
            membership_loader.selectinload(SchoolMembership.groups)
            .load_only(GroupModel.public_id, *_group_scalar_columns())
            .selectinload(GroupModel.roles)
            .load_only(RoleModel.public_id, *role_scalar_columns())
        )
        stmt = stmt.options(
            membership_loader.selectinload(SchoolMembership.roles).load_only(
                RoleModel.public_id,
                *role_scalar_columns(),
            )
        )
    if load.includes("legal_wards"):
        stmt = stmt.options(
            selectinload(UserModel.legal_wards).load_only(UserModel.public_id, *_user_scalar_columns())
        )
    if load.includes("legal_guardians"):
        stmt = stmt.options(
            selectinload(UserModel.legal_guardians).load_only(
                UserModel.public_id,
                *_user_scalar_columns(),
            )
        )
    return stmt


def _with_user_load_options(
    stmt: Select[UserModel],
    load: LoadSpec,
    attribute_map: dict[str, FieldColumn],
) -> Select[UserModel]:
    stmt = load_requested_scalar_attributes(
        stmt,
        UserModel.public_id,
        load,
        attribute_map,
    )
    return _with_user_related_load_options(stmt, load)


def _classify_patch_operation(parts: list[str]) -> str | None:
    """Classify one patch path: which relation does it touch, if any?

    Returns the relation name ("school_memberships", "legal_guardians" or
    "legal_wards") when the path needs relation handling, or None for plain
    scalar attributes (e.g. "/name").

    One rule governs all relations: memberships, guardians, wards, and a
    membership's groups/roles can be *linked and unlinked*, but the related
    objects themselves cannot be changed through a user patch. Paths that
    reach into a related object's attributes are rejected. The one
    membership attribute that is patchable is ``is_primary`` — it lives on
    the membership itself, not on a related object.

    Note that this is enforced on paths only. Op *values* may carry full
    object representations (patches generated by ``track_changes`` always
    do); references in them are resolved by public_id alone and all other
    fields are deliberately ignored, not rejected — detecting a value that
    deviates from the stored object would require fetching and diffing
    every referenced object.
    """
    top = parts[0]
    depth = len(parts)
    if top == "school_memberships":
        if depth <= 2:
            # /school_memberships             — replace the whole mapping
            # /school_memberships/<school_id> — add/remove/replace one membership
            return top
        if depth == 3 and parts[2] == "is_primary":
            # /school_memberships/<school_id>/is_primary — move the primary flag
            return top
        if depth <= 4 and parts[2] in ("groups", "roles"):
            # /school_memberships/<school_id>/groups       — replace the reference list
            # /school_memberships/<school_id>/groups/<idx> — link/unlink one reference
            # (likewise for .../roles)
            return top
        # Deeper paths target another membership attribute (e.g. school)
        # or the contents of a referenced group/role.
        raise UnsupportedOperation(f"Modifying {top!r} via patch is not supported.")
    if top in ("legal_guardians", "legal_wards"):
        if depth <= 2:
            # /legal_guardians       — replace the whole list
            # /legal_guardians/<idx> — link/unlink one reference
            return top
        # Deeper paths target attributes of the referenced user.
        raise UnsupportedOperation(f"Modifying {top!r} via patch is not supported.")
    # Scalar user attribute (e.g. /name, /email) — no relation handling needed.
    return None


def _check_modify_operations(
    operations: Sequence[JSONPathOperation],
) -> tuple[bool, bool, bool]:
    flags: dict[str, bool] = {
        "school_memberships": False,
        "legal_guardians": False,
        "legal_wards": False,
    }
    for op in operations:
        key = _classify_patch_operation(op["path"].lstrip("/").split("/"))
        if key is not None:
            flags[key] = True
    return flags["school_memberships"], flags["legal_guardians"], flags["legal_wards"]


def _school_role(targets: Mapping[str, ModelClass]) -> FieldColumn:
    role = cast("type[RoleModel]", targets["roles"])
    school = cast("type[SchoolModel]", targets["schools"])
    return cast(FieldColumn, role.name + ":school:" + school.name)


class SQLAlchemyUserManager(Manager[User]):
    _SCALAR_FIELD_MAP: dict[str, FieldColumn] = {
        "record_uid": UserModel.record_uid,
        "source_uid": UserModel.source_uid,
        "name": UserModel.name,
        "firstname": UserModel.firstname,
        "lastname": UserModel.lastname,
        "email": UserModel.email,
        "active": UserModel.active,
        "birthday": UserModel.birthday,
        "expiration_date": UserModel.expiration_date,
    }
    _NESTED_FIELD_REGISTRY: dict[str, JoinSpec] = {
        "groups": JoinSpec(
            relation_name="groups",
            target_model=GroupModel,
            join_path=(SchoolMembership, GroupMemberAssociation, GroupModel),
            join_type=JoinType.LEFT_OUTER,
            exposed_fields=get_exposed_fields(GroupModel),
        ),
        "roles": JoinSpec(
            relation_name="roles",
            target_model=RoleModel,
            join_path=(SchoolMembership, SchoolMembershipRoleAssociation, RoleModel),
            join_type=JoinType.LEFT_OUTER,
            exposed_fields=get_exposed_fields(RoleModel),
        ),
        "schools": JoinSpec(
            relation_name="schools",
            target_model=SchoolModel,
            join_path=(SchoolMembership, SchoolModel),
            join_type=JoinType.LEFT_OUTER,
            exposed_fields=get_exposed_fields(SchoolModel),
        ),
    }
    _COMPUTED_FIELDS: dict[str, ComputedField] = {
        "school_roles": ComputedField(roots=("roles", "schools"), build=_school_role),
    }
    _BASE_FIELD_MAP: dict[str, FieldColumn] = {
        "public_id": UserModel.public_id,
        **_SCALAR_FIELD_MAP,
    }
    _LOAD_ATTRIBUTE_MAP: dict[str, FieldColumn] = {
        **_SCALAR_FIELD_MAP,
        "udm_properties": UserModel.udm_properties,
    }
    _JSON_FIELD_MAP: dict[str, FieldColumn] = {
        "udm_properties": UserModel.udm_properties,
    }
    _FIELD_MAP: dict[str, FieldColumn] = compose_field_map(
        _BASE_FIELD_MAP,
        _NESTED_FIELD_REGISTRY,
    )

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _modify_query(
        self,
        public_id: UUID,
        modifies_memberships: bool,
        modifies_guardians: bool,
        modifies_wards: bool,
    ) -> Select[UserModel]:
        stmt = select(UserModel).where(UserModel.public_id == public_id)
        if modifies_memberships:
            stmt = stmt.options(
                selectinload(UserModel.school_memberships).selectinload(SchoolMembership.school),
                selectinload(UserModel.school_memberships).selectinload(SchoolMembership.groups),
                selectinload(UserModel.school_memberships).selectinload(SchoolMembership.roles),
            )
        if modifies_guardians:
            stmt = stmt.options(selectinload(UserModel.legal_guardians))
        if modifies_wards:
            stmt = stmt.options(selectinload(UserModel.legal_wards))
        return stmt

    async def get(self, public_id: UUID, *, load: LoadSpec | None = None) -> User:
        stmt = select(UserModel).where(UserModel.public_id == public_id)
        if load is not None:
            stmt = _with_user_load_options(stmt, load, self._LOAD_ATTRIBUTE_MAP)
        result = (await self._session.execute(stmt)).scalar_one_or_none()
        if result is None:
            raise EntityNotFound(object_type="User", public_id=str(public_id))
        return to_user(result)

    async def search(
        self,
        query: SearchQuery | None = None,
        *,
        sort_by: Sequence[SortSpec] = (),
        search_after: Sequence[FilterScalarValue] | None = None,
        limit: int | None = None,
        offset: int = 0,
        load: LoadSpec | None = None,
    ) -> Iterable[User]:
        stmt = select(UserModel)
        if load is not None:
            stmt = _with_user_load_options(stmt, load, self._LOAD_ATTRIBUTE_MAP)
        stmt = apply_search_query(
            stmt,
            query,
            self._FIELD_MAP,
            self._NESTED_FIELD_REGISTRY,
            json_field_map=self._JSON_FIELD_MAP,
            model=UserModel,
            any_context=AnyContext(UserModel, self._COMPUTED_FIELDS),
        )
        stmt = apply_sort(
            stmt,
            sort_by,
            self._FIELD_MAP,
            model=UserModel,
            default_field="public_id",
            registry=self._NESTED_FIELD_REGISTRY,
            search_after=search_after,
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        if offset:
            stmt = stmt.offset(offset)

        # One cache for the whole result set: rows repeat their related objects.
        cache = ConversionCache()
        return (to_user(model, cache) for model in (await self._session.execute(stmt)).scalars())

    async def create(
        self,
        data: User,
    ) -> None:
        user_model = to_user_model(data)
        relations = await resolve_user_create_relations(self._session, data)
        user_model.school_memberships = relations.school_memberships
        if relations.legal_wards is not None:
            user_model.legal_wards = relations.legal_wards
        if relations.legal_guardians is not None:
            user_model.legal_guardians = relations.legal_guardians

        self._session.add(user_model)
        await self._session.flush()

    async def modify(
        self,
        public_id: UUID,
        operations: Sequence[JSONPathOperation],
    ) -> None:
        m_memberships, m_guardians, m_wards = _check_modify_operations(operations)

        stmt = self._modify_query(public_id, m_memberships, m_guardians, m_wards)
        result = (await self._session.execute(stmt)).scalar_one_or_none()
        if result is None:
            raise EntityNotFound(object_type="User", public_id=str(public_id))

        user = to_user(result)
        target = apply_patch(operations=operations, current_domain_obj=user)
        UserValidator.validate(user_from_patch(target, result.public_id))

        source = to_json(user)
        await _apply_user_patch(result, target, source, self._session, operations)

    async def delete(self, public_id: UUID) -> None:
        stmt = delete(UserModel).where(UserModel.public_id == public_id)
        result = cast(CursorResult[None], await self._session.execute(stmt))
        if result.rowcount == 0:
            raise EntityNotFound(object_type="User", public_id=str(public_id))
