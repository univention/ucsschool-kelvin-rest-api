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
    User,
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
from ..v1.workgroup import (
    WorkGroupCreateModel,
    WorkGroupModel,
    WorkGroupPatchDocument,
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

_WORKGROUP_ROLE = "workgroup"

_WORKGROUP_ATTRS_V2 = (
    "name",
    "display_name",
    "create_share",
    "email",
    "roles",
    "allowed_email_senders_users",
    "allowed_email_senders_groups",
    "description",
    "udm_properties",
)
WORKGROUP_LOAD_SPEC_V2 = LoadSpec.from_attributes(*_WORKGROUP_ATTRS_V2, "members")
# Without the member list there is nothing to load it for, and loading it is
# most of what a whole-school listing costs.
WORKGROUP_LOAD_SPEC_V2_NO_MEMBERS = LoadSpec.from_attributes(*_WORKGROUP_ATTRS_V2)


@lru_cache(maxsize=1)
def get_logger() -> logging.Logger:
    return logging.getLogger(__name__)


def _get_relative_name(group: Group) -> str:
    """Strip school prefix from group name (e.g. 'SCHOOL-wgname' -> 'wgname')."""
    school_name = group.school.name
    if group.name.lower().startswith(f"{school_name.lower()}-"):
        return group.name[len(school_name) + 1 :]
    return group.name


def _public_id(obj: Group | User) -> UUID:
    """A loaded object's public id.

    Typed ``UUID | UnsetType`` on the domain object, because an attribute the
    load spec leaves out reads as unset. ``public_id`` is never left out.
    """
    return cast("UUID", obj.public_id)


def _is_workgroup(group: Group) -> bool:
    return _WORKGROUP_ROLE in {role.name for role in group.roles}


def _workgroup_dn_subjects(group: Group) -> tuple[list[UUID], list[UUID]]:
    """The group and user ids one work group needs resolved to DNs.

    The work group itself, the groups allowed to mail it, and the users allowed
    to mail it - collected so a search can resolve a page of them at once.
    """
    return (
        [_public_id(group)] + [_public_id(g) for g in group.allowed_email_senders_groups],
        [_public_id(u) for u in group.allowed_email_senders_users],
    )


async def _group_to_workgroup_model(
    group: Group,
    request: Request,
    session: KelvinStorageSession,
    dn_map: dict[UUID, str] | None = None,
    user_dn_map: dict[UUID, str] | None = None,
    with_users: bool = True,
) -> WorkGroupModel:
    group_public_ids = [_public_id(g) for g in group.allowed_email_senders_groups]
    user_public_ids = [_public_id(u) for u in group.allowed_email_senders_users]

    if dn_map is None or user_dn_map is None:
        mapper = sqlalchemy_mapper_factory(session)
        dn_map = await mapper.public_ids_to_dns(ObjectType.GROUP, [_public_id(group)] + group_public_ids)
        user_dn_map = (
            await mapper.public_ids_to_dns(ObjectType.USER, user_public_ids) if user_public_ids else {}
        )
    dn = dn_map.get(_public_id(group), "")

    allowed_email_senders_groups = sorted(dn_map[pid] for pid in group_public_ids if pid in dn_map)
    allowed_email_senders_users = sorted(
        user_dn_map[pid] for pid in user_public_ids if pid in user_dn_map
    )

    relative_name = _get_relative_name(group)
    school_name = group.school.name

    # None, not []: the caller asked to leave the members out, which is a
    # different answer from the group having none. Building these URLs is the
    # other half of what the member list costs, after loading it.
    users = (
        sorted(
            WorkGroupModel.scheme_and_quote(str(cached_url_for(request, "get", username=user.name)))
            for user in group.members
        )
        if with_users
        else None
    )

    ucsschool_roles = sorted(f"{role.name}:school:{school_name}" for role in group.roles)

    return WorkGroupModel(
        name=relative_name,
        school=WorkGroupModel.scheme_and_quote(
            str(cached_url_for(request, "school_get", school_name=school_name))
        ),
        description=group.description,
        users=users,
        create_share=group.create_share,
        email=group.email,
        allowed_email_senders_users=allowed_email_senders_users,
        allowed_email_senders_groups=allowed_email_senders_groups,
        ucsschool_roles=ucsschool_roles,
        url=WorkGroupModel.scheme_and_quote(
            str(cached_url_for(request, "get", workgroup_name=relative_name, school=school_name))
        ),
        dn=dn,
        udm_properties=mapped_udm_properties(group.udm_properties, "workgroup"),
    )


async def _groups_to_models(
    groups: list[Group], request: Request, session: KelvinStorageSession, with_users: bool
) -> list[WorkGroupModel]:
    # Two lookups for the whole page, as the user search already does: resolving
    # them per group is two round trips per group.
    mapper = sqlalchemy_mapper_factory(session)
    subjects = [_workgroup_dn_subjects(g) for g in groups]
    dn_map = await mapper.public_ids_to_dns(
        ObjectType.GROUP, [pid for group_ids, _user_ids in subjects for pid in group_ids]
    )
    user_ids = [pid for _group_ids, user_ids in subjects for pid in user_ids]
    user_dn_map = await mapper.public_ids_to_dns(ObjectType.USER, user_ids) if user_ids else {}
    return [
        await _group_to_workgroup_model(
            g, request, session, dn_map=dn_map, user_dn_map=user_dn_map, with_users=with_users
        )
        for g in groups
    ]


@router.get("/", response_model=list[WorkGroupModel], responses=LINK_HEADER_RESPONSES)
async def search(
    request: Request,
    school: Annotated[
        str,
        Query(
            ...,
            description=(
                "Name of school (``OU``) in which to search for workgroups "
                "(**case sensitive, exact match, required**)."
            ),
            min_length=2,
        ),
    ],
    logger: Annotated[logging.Logger, Depends(get_logger)],
    session: Annotated[KelvinStorageSession, Depends(get_storage_session)],
    _kelvin_reader: Annotated[LdapUser, Depends(get_kelvin_reader)],
    page: Annotated[PageRequest | None, Depends(page_request)],
    workgroup_name: Annotated[
        list[str] | None,
        Query(
            alias="name",
            description=(
                "List workgroups with these names. Repeat the parameter to ask for "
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
) -> ModelListResponse[WorkGroupModel]:
    with_users = "users" not in (exclude or [])
    load = WORKGROUP_LOAD_SPEC_V2 if with_users else WORKGROUP_LOAD_SPEC_V2_NO_MEMBERS
    query = _group_search_query(school, workgroup_name, role=_WORKGROUP_ROLE)
    logger.debug("v2 workgroup search query: %r", query)
    if page is None:
        groups = list(await session.groups.search(query, load=load))
        groups.sort(key=lambda g: g.name)
        return ModelListResponse(await _groups_to_models(groups, request, session, with_users))
    found = await search_page(session.groups, query, page, lambda g: g.name, load=load)
    return page_response(
        request, found, await _groups_to_models(found.items, request, session, with_users)
    )


@router.get("/{school}/{workgroup_name}", response_model=WorkGroupModel)
async def get(
    request: Request,
    workgroup_name: Annotated[str, Path(description="Name of the workgroup to fetch.")],
    school: Annotated[str, Path(description="Name of the school (OU).")],
    logger: Annotated[logging.Logger, Depends(get_logger)],
    session: Annotated[KelvinStorageSession, Depends(get_storage_session)],
    _kelvin_reader: Annotated[LdapUser, Depends(get_kelvin_reader)],
) -> WorkGroupModel:
    full_name = f"{school}-{workgroup_name}"
    # LDAP keeps group names unique regardless of case, but the Kelvin DB only
    # catches up eventually: a group deleted outside Kelvin can still be cached
    # next to a newly created one that differs only in case. The exact spelling
    # wins, so such a pair never answers with the stale one.
    results = sorted(
        (
            g
            for g in await session.groups.search(
                SearchQuery(where=Filter(field="name", op=Operator.IN_CI, value=(full_name,))),
                load=WORKGROUP_LOAD_SPEC_V2,
            )
            if _is_workgroup(g)
        ),
        key=lambda g: g.name != full_name,
    )
    if not results:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No object with name={workgroup_name!r} found or not authorized.",
        )
    logger.debug("v2 workgroup get: %r in school %r", workgroup_name, school)
    return await _group_to_workgroup_model(results[0], request, session)


async def create(
    workgroup: WorkGroupCreateModel,
    request: Request,
    udm: UDM = Depends(udm_ctx),
    logger: logging.Logger = Depends(v1_get_logger),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> WorkGroupModel:
    return await writer.write_group(
        "workgroup create",
        udm,
        None,
        lambda: v1_create(workgroup, request, udm, logger, authenticated_user),
    )


async def partial_update(
    workgroup_name: str,
    school: str,
    workgroup: WorkGroupPatchDocument,
    request: Request,
    udm: UDM = Depends(udm_ctx),
    logger: logging.Logger = Depends(v1_get_logger),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> WorkGroupModel:
    return await writer.write_group(
        "workgroup partial_update",
        udm,
        f"{school}-{workgroup_name}",
        lambda: v1_partial_update(
            workgroup_name, school, workgroup, request, udm, logger, authenticated_user
        ),
    )


async def complete_update(
    workgroup_name: str,
    school: str,
    workgroup: WorkGroupCreateModel,
    request: Request,
    udm: UDM = Depends(udm_ctx),
    logger: logging.Logger = Depends(v1_get_logger),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> WorkGroupModel:
    return await writer.write_group(
        "workgroup complete_update",
        udm,
        f"{school}-{workgroup_name}",
        lambda: v1_complete_update(
            workgroup_name, school, workgroup, request, udm, logger, authenticated_user
        ),
    )


async def delete(
    workgroup_name: str,
    school: str,
    request: Request,
    udm: UDM = Depends(udm_ctx),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> Response:
    return await writer.delete_group(
        "workgroup delete",
        udm,
        f"{school}-{workgroup_name}",
        lambda: v1_delete(workgroup_name, school, request, udm, authenticated_user),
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
    response_model=WorkGroupModel,
)
router.add_api_route(
    "/{school}/{workgroup_name}",
    partial_update,
    methods=["PATCH"],
    status_code=status.HTTP_200_OK,
    response_model=WorkGroupModel,
)
router.add_api_route(
    "/{school}/{workgroup_name}",
    complete_update,
    methods=["PUT"],
    status_code=status.HTTP_200_OK,
    response_model=WorkGroupModel,
)
router.add_api_route(
    "/{school}/{workgroup_name}",
    delete,
    methods=["DELETE"],
    status_code=status.HTTP_204_NO_CONTENT,
)

search.__doc__ = v1_search.__doc__
get.__doc__ = v1_get.__doc__
