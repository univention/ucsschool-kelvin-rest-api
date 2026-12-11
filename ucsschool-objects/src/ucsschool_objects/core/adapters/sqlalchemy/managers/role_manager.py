# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from ucsschool_objects.core.adapters.sqlalchemy.managers._shared import (
    load_requested_scalar_attributes,
)
from ucsschool_objects.core.adapters.sqlalchemy.mappers.to_domain import ConversionCache, to_role
from ucsschool_objects.core.adapters.sqlalchemy.mappers.to_orm import to_role_model
from ucsschool_objects.core.adapters.sqlalchemy.query_filter import apply_search_query, apply_sort
from ucsschool_objects.core.adapters.sqlalchemy.query_schema import (
    JoinSpec,
    compose_field_map,
)
from ucsschool_objects.core.domain.errors import EntityNotFound
from ucsschool_objects.core.domain.load_spec import LoadSpec
from ucsschool_objects.core.domain.models import Role
from ucsschool_objects.core.domain.ports.manager import JSONPathOperation, Manager
from ucsschool_objects.core.domain.query import FilterScalarValue, SearchQuery, SortSpec
from ucsschool_objects.database_models import Role as RoleModel

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from ucsschool_objects.core.adapters.sqlalchemy.query_schema import FieldColumn


class SQLAlchemyRoleManager(Manager[Role]):
    _SCALAR_FIELD_MAP: dict[str, FieldColumn] = {
        "name": RoleModel.name,
    }
    _NESTED_FIELD_REGISTRY: dict[str, JoinSpec] = {}
    _BASE_FIELD_MAP: dict[str, FieldColumn] = {
        "public_id": RoleModel.public_id,
        **_SCALAR_FIELD_MAP,
    }
    _LOAD_ATTRIBUTE_MAP: dict[str, FieldColumn] = {
        **_SCALAR_FIELD_MAP,
        "display_name": RoleModel.display_name,
    }
    _FIELD_MAP: dict[str, FieldColumn] = compose_field_map(
        _BASE_FIELD_MAP,
        _NESTED_FIELD_REGISTRY,
    )

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, public_id: UUID, *, load: LoadSpec | None = None) -> Role:
        stmt = select(RoleModel).where(RoleModel.public_id == public_id)
        stmt = load_requested_scalar_attributes(
            stmt,
            RoleModel.public_id,
            load,
            self._LOAD_ATTRIBUTE_MAP,
        )
        result = (await self._session.execute(stmt)).scalar_one_or_none()
        if result is None:
            raise EntityNotFound(object_type="Role", public_id=str(public_id))
        return to_role(result)

    async def search(
        self,
        query: SearchQuery | None = None,
        *,
        sort_by: Sequence[SortSpec] = (),
        search_after: Sequence[FilterScalarValue] | None = None,
        limit: int | None = None,
        offset: int = 0,
        load: LoadSpec | None = None,
    ) -> Iterable[Role]:
        stmt = select(RoleModel)
        stmt = load_requested_scalar_attributes(
            stmt,
            RoleModel.public_id,
            load,
            self._LOAD_ATTRIBUTE_MAP,
        )
        stmt = apply_search_query(
            stmt, query, self._FIELD_MAP, self._NESTED_FIELD_REGISTRY, model=RoleModel
        )
        stmt = apply_sort(
            stmt,
            sort_by,
            self._FIELD_MAP,
            model=RoleModel,
            default_field="public_id",
            registry=self._NESTED_FIELD_REGISTRY,
            search_after=search_after,
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        if offset:
            stmt = stmt.offset(offset)
        # One cache for the whole result set: rows repeat their related objects.
        # The roles themselves do not, so they are converted past the memo.
        cache = ConversionCache()
        return (
            to_role(model, cache, memoize=False)
            for model in (await self._session.execute(stmt)).scalars()
        )

    async def create(
        self,
        data: Role,
    ) -> None:
        role_model = to_role_model(data)

        self._session.add(role_model)
        await self._session.flush()

    async def modify(
        self,
        public_id: UUID,
        operations: Sequence[JSONPathOperation],
    ) -> None:
        raise NotImplementedError("Role modify is not implemented yet.")  # pragma: no cover

    async def delete(self, public_id: UUID) -> None:
        raise NotImplementedError("Role delete is not implemented yet.")  # pragma: no cover
