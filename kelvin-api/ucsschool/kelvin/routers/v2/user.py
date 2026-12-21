# SPDX-FileCopyrightText: 2020-2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import datetime
import logging
from collections.abc import Sequence
from functools import lru_cache
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request, Response, status
from ucsschool_objects import (
    And,
    AnyRelated,
    Filter,
    KelvinStorageSession,
    LoadSpec,
    Not,
    ObjectType,
    Operator,
    Or,
    QueryExpr,
    SearchQuery,
    User,
    make_wildcard_filter,
)
from ucsschool_objects.core.adapters.sqlalchemy import (
    sqlalchemy_mapper_factory,
)

from udm_rest_client import UDM

from ...config import UDM_MAPPING_CONFIG
from ...direct_write import DirectWriter
from ...ldap import LdapUser
from ...service.dependency import get_direct_writer, get_storage_session
from ...token_auth import get_kelvin_admin, get_kelvin_reader
from ...urls import cached_url_for
from ..v1.base import get_logger as v1_get_logger, udm_ctx
from ..v1.role import SchoolUserRole
from ..v1.user import (
    UserCreateModel,
    UserModel,
    UserPatchModel,
    complete_update as v1_complete_update,
    create as v1_create,
    delete as v1_delete,
    get as v1_get,
    partial_update as v1_partial_update,
    search as v1_search,
)
from ._filters import (
    name_filter as _name_filter,
    str_filter as _str_filter,
    ucsschool_role_filter as _ucsschool_role_filter,
)
from ._pagination import (
    LINK_HEADER_RESPONSES,
    PageRequest,
    page_request,
    page_response,
    search_page,
)
from ._responses import ModelListResponse
from .udm_properties import mapped_udm_properties

router = APIRouter()


@lru_cache(maxsize=1)
def get_logger() -> logging.Logger:
    return logging.getLogger(__name__)


logger = get_logger()

USER_LOAD_SPEC_V2 = LoadSpec.from_attributes(
    "record_uid",
    "source_uid",
    "name",
    "firstname",
    "lastname",
    "active",
    "school_memberships",
    "legal_wards",
    "legal_guardians",
    "public_id",
    "email",
    "birthday",
    "expiration_date",
    "udm_properties",
)


_KNOWN_SEARCH_PARAMS = frozenset(
    {
        "school",
        "name",
        "firstname",
        "lastname",
        "email",
        "record_uid",
        "source_uid",
        "birthday",
        "expiration_date",
        "disabled",
        "ucsschool_roles",
        "roles",
        "limit",
        "cursor",
    }
)

_MAX_UCSSCHOOL_ROLES = 20


def _udm_property_filters(request: Request) -> list[QueryExpr]:
    """Filters for configured mapped UDM properties given as query parameters.

    Mirrors v1: parameters that are neither known search parameters nor
    configured mapped properties are silently ignored. CONTAINS matches both
    scalar values (equality) and elements of multi-valued properties such as
    e-mail or phone. Digit values also compare as integers (e.g. uidNumber);
    '*' acts as a wildcard on scalar values.
    """
    configured = set(UDM_MAPPING_CONFIG.user)
    filters: list[QueryExpr] = []
    for param, value in request.query_params.items():
        if param in _KNOWN_SEARCH_PARAMS or param not in configured:
            continue
        field = f"udm_properties.{param}"
        if value.lstrip("-").isdigit():
            # The stored JSON value may be a number, a string of digits, or
            # a list containing one (e.g. phone numbers).
            sliced_value = value.lstrip("-")
            filters.append(
                Or(
                    clauses=(
                        Filter(field=field, op=Operator.EQ, value=int(sliced_value)),
                        Filter(field=field, op=Operator.CONTAINS, value=sliced_value),
                    )
                )
            )
        elif "*" in value:
            filters.append(make_wildcard_filter(field, value, case_insensitive=True))
        else:
            filters.append(Filter(field=field, op=Operator.CONTAINS, value=value))
    return filters


def _name_clauses(values: Sequence[str]) -> list[QueryExpr]:
    names = [value for value in values if value]
    return [_name_filter("name", names)] if names else []


def _ucsschool_role_clauses(values: Sequence[str]) -> list[QueryExpr]:
    roles = list(dict.fromkeys(values))
    if len(roles) > _MAX_UCSSCHOOL_ROLES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"At most {_MAX_UCSSCHOOL_ROLES} different values of 'ucsschool_roles' are allowed.",
        )
    try:
        return [_ucsschool_role_filter(value) for value in roles]
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


_V1_EXCLUSIVE_ROLES = {
    SchoolUserRole.teacher: SchoolUserRole.staff,
    SchoolUserRole.staff: SchoolUserRole.teacher,
}


def _role_membership_clause(role: SchoolUserRole) -> AnyRelated:
    return AnyRelated(Filter(field="roles.name", op=Operator.EQ, value=role.value))


def _role_clauses(roles: Sequence[SchoolUserRole]) -> list[QueryExpr]:
    wanted = set(roles)
    clauses: list[QueryExpr] = [_role_membership_clause(role) for role in sorted(wanted)]
    return clauses + [
        Not(_role_membership_clause(other))
        for role, other in _V1_EXCLUSIVE_ROLES.items()
        if role in wanted and other not in wanted
    ]


def _build_query(
    school: str | None,
    name: Sequence[str] | None,
    firstname: str | None,
    lastname: str | None,
    email: str | None,
    record_uid: str | None,
    source_uid: str | None,
    birthday: datetime.date | None,
    expiration_date: datetime.date | None,
    disabled: bool | None,
    ucsschool_roles: Sequence[str] | None = None,
    roles: Sequence[SchoolUserRole] | None = None,
    extra_clauses: list[QueryExpr] | None = None,
) -> SearchQuery | None:
    clauses: list[QueryExpr] = list(extra_clauses or [])
    clauses.extend(_name_clauses(name or ()))
    clauses.extend(_ucsschool_role_clauses(ucsschool_roles or ()))
    clauses.extend(_role_clauses(roles or ()))
    clauses.extend(
        _str_filter(field, value, case_insensitive=case_insensitive)
        for field, value, case_insensitive in (
            ("schools.name", school, True),
            ("firstname", firstname, True),
            ("lastname", lastname, True),
            ("email", email, True),
            ("record_uid", record_uid, False),
            ("source_uid", source_uid, False),
        )
        if value
    )
    clauses.extend(
        Filter(field=field, op=Operator.EQ, value=value)
        for field, value in (
            ("birthday", birthday),
            ("expiration_date", expiration_date),
            ("active", None if disabled is None else not disabled),
        )
        if value is not None
    )

    if not clauses:
        return None
    if len(clauses) == 1:
        return SearchQuery(where=clauses[0])
    return SearchQuery(where=And(clauses=tuple(clauses)))


def _school_classes_and_workgroups(
    user: User,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    # Only schools that actually have a class/workgroup get an entry, matching
    # v1 — do not pre-seed every membership's school with an empty list.
    school_classes: dict[str, list[str]] = {}
    workgroups: dict[str, list[str]] = {}

    for group in user.groups:
        role_names = [role.name for role in group.roles]
        relative_name = group.name.removeprefix(f"{group.school.name}-")
        if "school_class" in role_names:
            school_classes.setdefault(group.school.name, []).append(relative_name)
        if "workgroup" in role_names:
            workgroups.setdefault(group.school.name, []).append(relative_name)

    # user.groups is a set, so the per-school lists are built in arbitrary
    # order; sort them for deterministic, v1-equivalent output.
    for names in school_classes.values():
        names.sort()
    for names in workgroups.values():
        names.sort()

    return school_classes, workgroups


async def _user_to_model(
    user: User,
    request: Request,
    session: KelvinStorageSession,
    dn_map: dict[UUID, str] | None = None,
) -> UserModel:
    def url(name: str, **kwargs: Any) -> str:
        return UserModel.scheme_and_quote(str(cached_url_for(request, name, **kwargs)))

    if dn_map is None:
        mapper = sqlalchemy_mapper_factory(session)
        dn_map = await mapper.public_ids_to_dns(ObjectType.USER, [user.public_id])
    dn = dn_map[user.public_id]

    schools = sorted(
        url("school_get", school_name=school_membership.school.name)
        for school_membership in user.school_memberships.values()
    )

    ucsschool_roles: list[str] = []
    for membership in user.school_memberships.values():
        for role in membership.roles:
            ucsschool_roles.append(f"{role.name}:school:{membership.school.name}")

    roles: set[SchoolUserRole] = set()

    for role in user.roles:
        try:
            roles.add(SchoolUserRole(role.name))
        except ValueError:
            logger.error(f"Unknown role name: {role.name=}. Omitting role.")

    school_classes, workgroups = _school_classes_and_workgroups(user)

    role_urls = [url("get", role_name=role.value) for role in sorted(roles)]

    legal_guardian_urls = [url("get", username=guardian.name) for guardian in user.legal_guardians]
    legal_ward_urls = [url("get", username=ward.name) for ward in user.legal_wards]

    school = url("school_get", school_name=user.primary_school.name)

    return UserModel(
        school=school,
        dn=dn,
        name=user.name,
        firstname=user.firstname,
        lastname=user.lastname,
        birthday=user.birthday,
        disabled=not user.active,
        email=user.email,
        expiration_date=user.expiration_date,
        record_uid=user.record_uid,
        source_uid=user.source_uid,
        url=url("get", username=user.name),
        schools=schools,
        roles=role_urls,
        school_classes=school_classes,
        workgroups=workgroups,
        ucsschool_roles=ucsschool_roles,
        legal_guardians=legal_guardian_urls,
        legal_wards=legal_ward_urls,
        udm_properties=mapped_udm_properties(user.udm_properties, "user"),
    )


_unlisted_users: set[UUID] = set()


async def _users_to_models(
    users: list[User], request: Request, session: KelvinStorageSession
) -> list[UserModel]:
    listed: list[User] = []
    for user in users:
        if any(membership.is_primary for membership in user.school_memberships.values()):
            listed.append(user)
        elif cast(UUID, user.public_id) not in _unlisted_users:
            # Only a lost delete event leaves a user without its primary
            # school; it must not fail the list for every client.
            _unlisted_users.add(cast(UUID, user.public_id))
            logger.warning(f"Not listing user {user.name!r} ({user.public_id}): no primary school.")
    mapper = sqlalchemy_mapper_factory(session)
    dn_map = await mapper.public_ids_to_dns(
        ObjectType.USER, [cast(UUID, user.public_id) for user in listed]
    )
    return [await _user_to_model(u, request, session, dn_map=dn_map) for u in listed]


@router.get("/", response_model=list[UserModel], responses=LINK_HEADER_RESPONSES)
async def search(
    request: Request,
    page: Annotated[PageRequest | None, Depends(page_request)],
    school: str = Query(
        None,
        description="List only users that are members of matching school(s) (OUs).",
    ),
    username: Annotated[
        list[str] | None,
        Query(
            alias="name",
            description=(
                "List users with this username. May be repeated to retrieve several users in one "
                "request, which is much faster than fetching them one by one."
            ),
            title="name",
        ),
    ] = None,
    firstname: str = Query(None),
    lastname: str = Query(None),
    email: str = Query(None),
    record_uid: str = Query(None),
    source_uid: str = Query(None),
    birthday: datetime.date = Query(None, description="Exact match only. Format must be YYYY-MM-DD."),
    expiration_date: datetime.date = Query(
        None, description="Exact match only. Format must be YYYY-MM-DD."
    ),
    disabled: bool = Query(None),
    ucsschool_roles: Annotated[
        list[str] | None,
        Query(
            description=(
                "List users that have all of these entries in their list of ucsschool_roles. "
                "May be repeated. `*` is a wildcard, and matching is case-insensitive. Only "
                "entries with the context type `school` can match, as only these are stored "
                "for version 2, so `*` alone lists the users with at least one such entry, "
                "and a value with another context type is rejected. "
                f"At most {_MAX_UCSSCHOOL_ROLES} different values."
            ),
        ),
    ] = None,
    roles: Annotated[
        list[SchoolUserRole] | None,
        Query(
            description=(
                "List users that have each of these roles, at any of their schools. May be repeated. "
                "`teacher` without `staff` excludes users who are also staff, and `staff` without "
                "`teacher` excludes users who are also teachers. Version 2 accepts every "
                "combination, unlike version 1, which accepts only a single role or `staff` with "
                "`teacher`. A combination that no user can have, for example `student` with "
                "`teacher`, returns an empty list. The roles are read from the user's "
                "`ucsschool_roles` entries with the context type `school`, not from the LDAP "
                "object classes as in version 1."
            ),
        ),
    ] = None,
    logger: logging.Logger = Depends(get_logger),
    session: KelvinStorageSession = Depends(get_storage_session),
    kelvin_reader: LdapUser = Depends(get_kelvin_reader),
) -> ModelListResponse[UserModel]:
    query = _build_query(
        school=school,
        name=username,
        firstname=firstname,
        lastname=lastname,
        email=email,
        record_uid=record_uid,
        source_uid=source_uid,
        birthday=birthday,
        expiration_date=expiration_date,
        disabled=disabled,
        ucsschool_roles=ucsschool_roles,
        roles=roles,
        extra_clauses=_udm_property_filters(request),
    )
    logger.debug("v2 user search query: %r", query)
    if page is None:
        users = list(await session.users.search(query, load=USER_LOAD_SPEC_V2))
        users.sort(key=lambda u: u.name)
        return ModelListResponse(await _users_to_models(users, request, session))
    found = await search_page(session.users, query, page, lambda u: u.name, load=USER_LOAD_SPEC_V2)
    return page_response(request, found, await _users_to_models(found.items, request, session))


@router.get("/{username}", response_model=UserModel)
async def get(
    request: Request,
    username: str = Path(..., description="Name of the school user to fetch."),
    logger: logging.Logger = Depends(get_logger),
    session: KelvinStorageSession = Depends(get_storage_session),
    kelvin_reader: LdapUser = Depends(get_kelvin_reader),
) -> UserModel:
    # LDAP keeps usernames unique regardless of case, but the Kelvin DB only
    # catches up eventually: a user deleted outside Kelvin can still be cached
    # next to a newly created one that differs only in case. The exact spelling
    # wins, so such a pair never answers with the stale one.
    results = sorted(
        await session.users.search(
            SearchQuery(where=Filter(field="name", op=Operator.IN_CI, value=(username,))),
            load=USER_LOAD_SPEC_V2,
        ),
        key=lambda user: user.name != username,
    )
    if not results:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No object with name={username!r} found or not authorized.",
        )
    return await _user_to_model(results[0], request, session, dn_map=None)


async def create(
    request: Request,
    request_user: UserCreateModel = Body(
        ...,
        alias="user",
        title="user",
    ),
    logger: logging.Logger = Depends(v1_get_logger),
    udm: UDM = Depends(udm_ctx),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> UserModel:
    return await writer.write_user(
        "user create",
        udm,
        None,
        lambda: v1_create(request, request_user, logger, udm, authenticated_user),
    )


async def partial_update(
    username: str,
    user: UserPatchModel,
    request: Request,
    logger: logging.Logger = Depends(v1_get_logger),
    udm: UDM = Depends(udm_ctx),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> UserModel:
    return await writer.write_user(
        "user partial_update",
        udm,
        username,
        lambda: v1_partial_update(username, user, request, logger, udm, authenticated_user),
    )


async def complete_update(
    username: str,
    user: UserCreateModel,
    request: Request,
    logger: logging.Logger = Depends(v1_get_logger),
    udm: UDM = Depends(udm_ctx),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> UserModel:
    return await writer.write_user(
        "user complete_update",
        udm,
        username,
        lambda: v1_complete_update(username, user, request, logger, udm, authenticated_user),
    )


async def delete(
    username: str,
    request: Request,
    udm: UDM = Depends(udm_ctx),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> Response:
    return await writer.delete_user(
        "user delete", udm, username, lambda: v1_delete(username, request, udm, authenticated_user)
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
    response_model=UserModel,
)
router.add_api_route(
    "/{username}",
    partial_update,
    methods=["PATCH"],
    status_code=status.HTTP_200_OK,
    response_model=UserModel,
)
router.add_api_route(
    "/{username}",
    complete_update,
    methods=["PUT"],
    status_code=status.HTTP_200_OK,
    response_model=UserModel,
)
router.add_api_route(
    "/{username}",
    delete,
    methods=["DELETE"],
    status_code=status.HTTP_204_NO_CONTENT,
)

search.__doc__ = v1_search.__doc__
get.__doc__ = v1_get.__doc__
