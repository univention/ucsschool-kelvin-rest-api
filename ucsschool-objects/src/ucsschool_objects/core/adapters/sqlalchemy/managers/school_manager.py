# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from sqlalchemy import delete, select
from sqlalchemy.engine import CursorResult

from ucsschool_objects.core.adapters.sqlalchemy.managers._shared import (
    apply_patch,
    load_requested_scalar_attributes,
)
from ucsschool_objects.core.adapters.sqlalchemy.mappers.to_domain import (
    ConversionCache,
    school_from_patch,
    to_school,
)
from ucsschool_objects.core.adapters.sqlalchemy.mappers.to_orm import to_school_model
from ucsschool_objects.core.adapters.sqlalchemy.query_filter import apply_search_query, apply_sort
from ucsschool_objects.core.adapters.sqlalchemy.query_schema import (
    JoinSpec,
    compose_field_map,
)
from ucsschool_objects.core.domain.errors import EntityNotFound
from ucsschool_objects.core.domain.load_spec import LoadSpec
from ucsschool_objects.core.domain.models import School
from ucsschool_objects.core.domain.ports.manager import JSONPathOperation, Manager
from ucsschool_objects.core.domain.query import FilterScalarValue, SearchQuery, SortSpec
from ucsschool_objects.core.domain.validators import SchoolValidator
from ucsschool_objects.database_models import (
    School as SchoolModel,
    SchoolMembership as SchoolMembershipModel,
    User as UserModel,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from ucsschool_objects.core.adapters.sqlalchemy.query_schema import FieldColumn
    from ucsschool_objects.core.domain.json import PatchDict


def _apply_school_patch(model: SchoolModel, patched: PatchDict) -> None:
    model.record_uid = cast(str, patched["record_uid"])
    model.source_uid = cast(str, patched["source_uid"])
    model.name = cast(str, patched["name"])
    model.display_name = cast(str, patched["display_name"])
    model.class_share_file_server = cast(str | None, patched["class_share_file_server"])
    model.home_share_file_server = cast(str | None, patched["home_share_file_server"])
    model.educational_servers = list(cast(list[str], patched["educational_servers"]))
    model.administrative_servers = list(cast(list[str], patched["administrative_servers"]))
    model.udm_properties = cast("dict[str, object]", patched["udm_properties"])


class SQLAlchemySchoolManager(Manager[School]):
    _SCALAR_FIELD_MAP: dict[str, FieldColumn] = {
        "record_uid": SchoolModel.record_uid,
        "source_uid": SchoolModel.source_uid,
        "name": SchoolModel.name,
        "class_share_file_server": SchoolModel.class_share_file_server,
        "home_share_file_server": SchoolModel.home_share_file_server,
    }
    _NESTED_FIELD_REGISTRY: dict[str, JoinSpec] = {}
    _BASE_FIELD_MAP: dict[str, FieldColumn] = {
        "public_id": SchoolModel.public_id,
        **_SCALAR_FIELD_MAP,
    }
    _LOAD_ATTRIBUTE_MAP: dict[str, FieldColumn] = {
        **_SCALAR_FIELD_MAP,
        "udm_properties": SchoolModel.udm_properties,
    }
    _JSON_FIELD_MAP: dict[str, FieldColumn] = {
        "udm_properties": SchoolModel.udm_properties,
    }
    _FIELD_MAP: dict[str, FieldColumn] = compose_field_map(
        _BASE_FIELD_MAP,
        _NESTED_FIELD_REGISTRY,
    )

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, public_id: UUID, *, load: LoadSpec | None = None) -> School:
        stmt = select(SchoolModel).where(SchoolModel.public_id == public_id)
        stmt = load_requested_scalar_attributes(
            stmt,
            SchoolModel.public_id,
            load,
            self._LOAD_ATTRIBUTE_MAP,
        )
        result = (await self._session.execute(stmt)).scalar_one_or_none()
        if result is None:
            raise EntityNotFound(object_type="School", public_id=str(public_id))
        return to_school(result)

    async def search(
        self,
        query: SearchQuery | None = None,
        *,
        sort_by: Sequence[SortSpec] = (),
        search_after: Sequence[FilterScalarValue] | None = None,
        limit: int | None = None,
        offset: int = 0,
        load: LoadSpec | None = None,
    ) -> Iterable[School]:
        stmt = select(SchoolModel)
        stmt = load_requested_scalar_attributes(
            stmt,
            SchoolModel.public_id,
            load,
            self._LOAD_ATTRIBUTE_MAP,
        )
        stmt = apply_search_query(
            stmt,
            query,
            self._FIELD_MAP,
            self._NESTED_FIELD_REGISTRY,
            json_field_map=self._JSON_FIELD_MAP,
            model=SchoolModel,
        )
        stmt = apply_sort(
            stmt,
            sort_by,
            self._FIELD_MAP,
            model=SchoolModel,
            default_field="public_id",
            registry=self._NESTED_FIELD_REGISTRY,
            search_after=search_after,
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        if offset:
            stmt = stmt.offset(offset)
        # One cache for the whole result set: rows repeat their related objects.
        # The schools themselves do not, so they are converted past the memo.
        cache = ConversionCache()
        return (
            to_school(model, cache, memoize=False)
            for model in (await self._session.execute(stmt)).scalars()
        )

    async def create(
        self,
        data: School,
    ) -> None:
        school_model = to_school_model(data)
        self._session.add(school_model)
        await self._session.flush()

    async def modify(
        self,
        public_id: UUID,
        operations: Sequence[JSONPathOperation],
    ) -> None:
        stmt = select(SchoolModel).where(SchoolModel.public_id == public_id)
        result = (await self._session.execute(stmt)).scalar_one_or_none()
        if result is None:
            raise EntityNotFound(object_type="School", public_id=str(public_id))

        current_domain = to_school(result)
        patched = apply_patch(operations=operations, current_domain_obj=current_domain)
        SchoolValidator.validate(school_from_patch(patched, result.public_id))
        _apply_school_patch(result, patched)

    async def delete(self, public_id: UUID) -> None:
        # A user lives in its primary school's OU and is deleted with it in
        # LDAP. Without its own delete event, it would be left without one.
        school_id = select(SchoolModel.id).where(SchoolModel.public_id == public_id).scalar_subquery()
        living_here = select(SchoolMembershipModel.user_id).where(
            SchoolMembershipModel.school_id == school_id, SchoolMembershipModel.is_primary
        )
        _ = await self._session.execute(
            delete(UserModel)
            .where(UserModel.id.in_(living_here))
            .execution_options(synchronize_session=False)
        )
        stmt = delete(SchoolModel).where(SchoolModel.public_id == public_id)
        result = cast(CursorResult[None], await self._session.execute(stmt))
        if result.rowcount == 0:
            raise EntityNotFound(object_type="School", public_id=str(public_id))
