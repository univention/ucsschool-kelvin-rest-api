# SPDX-FileCopyrightText: 2020-2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import logging
from functools import lru_cache
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from ucsschool_objects import (
    Filter,
    Group,
    KelvinStorageSession,
    LoadSpec,
    Operator,
    SearchQuery,
)
from ucsschool_objects.core.adapters.sqlalchemy import (
    sqlalchemy_mapper_factory,
)
from ucsschool_objects.core.domain.ports.dn_mapper import ObjectType

from udm_rest_client import UDM

from ...direct_write import DirectWriter
from ...ldap import LdapUser
from ...service.dependency import get_direct_writer, get_storage_session
from ...token_auth import get_kelvin_admin, get_kelvin_reader
from ...urls import cached_url_for
from ..v1.base import get_logger as v1_get_logger, udm_ctx
from ..v1.school_class import (
    SchoolClassCreateModel,
    SchoolClassModel,
    SchoolClassPatchDocument,
    complete_update as v1_complete_update,
    create as v1_create,
    delete as v1_delete,
    get as v1_get,
    partial_update as v1_partial_update,
    search as v1_search,
)
from ._filters import group_search_query as _group_search_query
from ._pagination import LINK_HEADER_RESPONSES, PageRequest, page_request, page_response, search_page
from ._responses import ModelListResponse
from .udm_properties import mapped_udm_properties

router = APIRouter()

_SCHOOL_CLASS_ROLE = "school_class"

_SCHOOL_CLASS_ATTRS_V2 = (
    "name",
    "display_name",
    "create_share",
    "roles",
    "description",
    "udm_properties",
)
SCHOOL_CLASS_LOAD_SPEC_V2 = LoadSpec.from_attributes(*_SCHOOL_CLASS_ATTRS_V2, "members")
# Without the member list there is nothing to load it for, and loading it is
# most of what a whole-school listing costs.
SCHOOL_CLASS_LOAD_SPEC_V2_NO_MEMBERS = LoadSpec.from_attributes(*_SCHOOL_CLASS_ATTRS_V2)


@lru_cache(maxsize=1)
def get_logger() -> logging.Logger:
    return logging.getLogger(__name__)


def _get_relative_name(group: Group) -> str:
    """Strip school prefix from group name (e.g. 'SCHOOL-classname' -> 'classname')."""
    school_name = group.school.name
    if group.name.lower().startswith(f"{school_name.lower()}-"):
        return group.name[len(school_name) + 1 :]
    return group.name


def _public_id(obj: Group) -> UUID:
    """A loaded object's public id.

    Typed ``UUID | UnsetType`` on the domain object, because an attribute the
    load spec leaves out reads as unset. ``public_id`` is never left out.
    """
    return cast("UUID", obj.public_id)


def _is_school_class(group: Group) -> bool:
    return _SCHOOL_CLASS_ROLE in {role.name for role in group.roles}


async def _group_to_school_class_model(
    group: Group,
    request: Request,
    session: KelvinStorageSession,
    dn_map: dict[UUID, str] | None = None,
    with_users: bool = True,
) -> SchoolClassModel:
    if dn_map is None:
        mapper = sqlalchemy_mapper_factory(session)
        dn_map = await mapper.public_ids_to_dns(ObjectType.GROUP, [_public_id(group)])
    dn = dn_map.get(_public_id(group), "")

    relative_name = _get_relative_name(group)
    school_name = group.school.name

    # None, not []: the caller asked to leave the members out, which is a
    # different answer from the group having none. Building these URLs is the
    # other half of what the member list costs, after loading it.
    users = (
        sorted(
            SchoolClassModel.scheme_and_quote(str(cached_url_for(request, "get", username=user.name)))
            for user in group.members
        )
        if with_users
        else None
    )

    ucsschool_roles = sorted(f"{role.name}:school:{school_name}" for role in group.roles)

    return SchoolClassModel(
        name=relative_name,
        school=SchoolClassModel.scheme_and_quote(
            str(cached_url_for(request, "school_get", school_name=school_name))
        ),
        description=group.description,
        users=users,
        create_share=group.create_share,
        ucsschool_roles=ucsschool_roles,
        url=SchoolClassModel.scheme_and_quote(
            str(cached_url_for(request, "get", class_name=relative_name, school=school_name))
        ),
        dn=dn,
        udm_properties=mapped_udm_properties(group.udm_properties, "school_class"),
    )


async def _groups_to_models(
    groups: list[Group], request: Request, session: KelvinStorageSession, with_users: bool
) -> list[SchoolClassModel]:
    # One lookup for the whole page, as the user search already does: resolving
    # a DN per group is one round trip per group.
    mapper = sqlalchemy_mapper_factory(session)
    dn_map = await mapper.public_ids_to_dns(ObjectType.GROUP, [_public_id(g) for g in groups])
    return [
        await _group_to_school_class_model(g, request, session, dn_map=dn_map, with_users=with_users)
        for g in groups
    ]


@router.get("/", response_model=list[SchoolClassModel], responses=LINK_HEADER_RESPONSES)
async def search(
    request: Request,
    school: Annotated[
        str,
        Query(
            ...,
            description=(
                "Name of school (``OU``) in which to search for classes "
                "(**case sensitive, exact match, required**)."
            ),
            min_length=2,
        ),
    ],
    logger: Annotated[logging.Logger, Depends(get_logger)],
    session: Annotated[KelvinStorageSession, Depends(get_storage_session)],
    _kelvin_reader: Annotated[LdapUser, Depends(get_kelvin_reader)],
    page: Annotated[PageRequest | None, Depends(page_request)],
    class_name: Annotated[
        list[str] | None,
        Query(
            alias="name",
            description=(
                "List classes with these names. Repeat the parameter to ask for "
                "several at once; each value may use ``*`` as a case-insensitive "
                "wildcard. (optional)"
            ),
            title="name",
        ),
    ] = None,
    exclude: Annotated[
        list[Literal["users"]] | None,
        Query(
            description=(
                "Optional parts of the representation to leave out. ``users`` drops "
                "the member list: it is by far the most expensive part of the "
                "response, and a caller that only needs names and descriptions "
                "should not pay for it. May be repeated. Left out, ``users`` is "
                "``null``, which is not the same as ``[]`` - that would mean the "
                "group has no members. Do not ``PUT`` such an item back unchanged: "
                "``PUT`` reads ``users: null`` as an empty member list."
            ),
        ),
    ] = None,
) -> ModelListResponse[SchoolClassModel]:
    with_users = "users" not in (exclude or [])
    load = SCHOOL_CLASS_LOAD_SPEC_V2 if with_users else SCHOOL_CLASS_LOAD_SPEC_V2_NO_MEMBERS
    query = _group_search_query(school, class_name, role=_SCHOOL_CLASS_ROLE)
    logger.debug("v2 school_class search query: %r", query)
    if page is None:
        groups = list(await session.groups.search(query, load=load))
        groups.sort(key=lambda g: g.name)
        return ModelListResponse(await _groups_to_models(groups, request, session, with_users))
    found = await search_page(session.groups, query, page, lambda g: g.name, load=load)
    return page_response(
        request, found, await _groups_to_models(found.items, request, session, with_users)
    )


@router.get("/{school}/{class_name}", response_model=SchoolClassModel)
async def get(
    request: Request,
    class_name: Annotated[str, Path(description="Name of the school class to fetch.")],
    school: Annotated[str, Path(description="Name of the school (OU).")],
    logger: Annotated[logging.Logger, Depends(get_logger)],
    session: Annotated[KelvinStorageSession, Depends(get_storage_session)],
    _kelvin_reader: Annotated[LdapUser, Depends(get_kelvin_reader)],
) -> SchoolClassModel:
    full_name = f"{school}-{class_name}"
    # LDAP keeps group names unique regardless of case, but the Kelvin DB only
    # catches up eventually: a group deleted outside Kelvin can still be cached
    # next to a newly created one that differs only in case. The exact spelling
    # wins, so such a pair never answers with the stale one.
    results = sorted(
        (
            g
            for g in await session.groups.search(
                SearchQuery(where=Filter(field="name", op=Operator.IN_CI, value=(full_name,))),
                load=SCHOOL_CLASS_LOAD_SPEC_V2,
            )
            if _is_school_class(g)
        ),
        key=lambda g: g.name != full_name,
    )
    if not results:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No object with name={class_name!r} found or not authorized.",
        )
    logger.debug("v2 school_class get: %r in school %r", class_name, school)
    return await _group_to_school_class_model(results[0], request, session)


async def create(
    school_class: SchoolClassCreateModel,
    request: Request,
    udm: UDM = Depends(udm_ctx),
    logger: logging.Logger = Depends(v1_get_logger),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> SchoolClassModel:
    return await writer.write_group(
        "school_class create",
        udm,
        None,
        lambda: v1_create(school_class, request, udm, logger, authenticated_user),
    )


async def partial_update(
    class_name: str,
    school: str,
    school_class: SchoolClassPatchDocument,
    request: Request,
    udm: UDM = Depends(udm_ctx),
    logger: logging.Logger = Depends(v1_get_logger),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> SchoolClassModel:
    return await writer.write_group(
        "school_class partial_update",
        udm,
        f"{school}-{class_name}",
        lambda: v1_partial_update(
            class_name, school, school_class, request, udm, logger, authenticated_user
        ),
    )


async def complete_update(
    class_name: str,
    school: str,
    school_class: SchoolClassCreateModel,
    request: Request,
    udm: UDM = Depends(udm_ctx),
    logger: logging.Logger = Depends(v1_get_logger),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> SchoolClassModel:
    return await writer.write_group(
        "school_class complete_update",
        udm,
        f"{school}-{class_name}",
        lambda: v1_complete_update(
            class_name, school, school_class, request, udm, logger, authenticated_user
        ),
    )


async def delete(
    class_name: str,
    school: str,
    request: Request,
    udm: UDM = Depends(udm_ctx),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> Response:
    return await writer.delete_group(
        "school_class delete",
        udm,
        f"{school}-{class_name}",
        lambda: v1_delete(class_name, school, request, udm, authenticated_user),
    )


# Set before the routes are added: FastAPI reads the description from them then.
create.__doc__ = v1_create.__doc__
partial_update.__doc__ = v1_partial_update.__doc__
complete_update.__doc__ = v1_complete_update.__doc__
delete.__doc__ = v1_delete.__doc__

router.add_api_route(
    "/",
    create,
    methods=["POST"],
    status_code=status.HTTP_201_CREATED,
    response_model=SchoolClassModel,
)
router.add_api_route(
    "/{school}/{class_name}",
    partial_update,
    methods=["PATCH"],
    status_code=status.HTTP_200_OK,
    response_model=SchoolClassModel,
)
router.add_api_route(
    "/{school}/{class_name}",
    complete_update,
    methods=["PUT"],
    status_code=status.HTTP_200_OK,
    response_model=SchoolClassModel,
)
router.add_api_route(
    "/{school}/{class_name}",
    delete,
    methods=["DELETE"],
    status_code=status.HTTP_204_NO_CONTENT,
)

search.__doc__ = v1_search.__doc__
get.__doc__ = v1_get.__doc__
