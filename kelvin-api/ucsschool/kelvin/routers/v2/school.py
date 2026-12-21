# SPDX-FileCopyrightText: 2020-2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import logging
from functools import lru_cache
from typing import Annotated, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    status,
)
from ucsschool_objects import (
    Filter,
    KelvinStorageSession,
    Operator,
    School,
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
from ..v1.school import (
    SchoolCreateModel,
    SchoolModel,
    school_create as v1_school_create,
    school_exists as v1_school_exists,
    school_get as v1_school_get,
    school_search as v1_school_search,
)
from ._filters import str_filter as _str_filter
from ._pagination import LINK_HEADER_RESPONSES, PageRequest, page_request, page_response, search_page
from ._responses import ModelListResponse
from .udm_properties import mapped_udm_properties

router = APIRouter()


@lru_cache(maxsize=1)
def get_logger() -> logging.Logger:
    return logging.getLogger(__name__)


async def _school_to_model(
    school: School, request: Request, session: KelvinStorageSession
) -> SchoolModel:
    mapper = sqlalchemy_mapper_factory(session)
    dn_map = await mapper.public_ids_to_dns(ObjectType.SCHOOL, [school.public_id])
    dn = dn_map.get(school.public_id, "")

    return SchoolModel(
        name=school.name,
        display_name=school.display_name or None,
        educational_servers=sorted(school.educational_servers) if school.educational_servers else [],
        administrative_servers=sorted(school.administrative_servers)
        if school.administrative_servers
        else [],
        class_share_file_server=school.class_share_file_server,
        home_share_file_server=school.home_share_file_server,
        url=SchoolModel.scheme_and_quote(
            str(cached_url_for(request, "school_get", school_name=school.name))
        ),
        dn=dn,
        ucsschool_roles=[f"school:school:{school.name}"],
        udm_properties=mapped_udm_properties(school.udm_properties, "school"),
    )


@router.get("/", response_model=list[SchoolModel], responses=LINK_HEADER_RESPONSES)
async def search(
    request: Request,
    logger: Annotated[logging.Logger, Depends(get_logger)],
    session: Annotated[KelvinStorageSession, Depends(get_storage_session)],
    _kelvin_reader: Annotated[LdapUser, Depends(get_kelvin_reader)],
    page: Annotated[PageRequest | None, Depends(page_request)],
    name_filter: Annotated[
        str | None,
        Query(
            alias="name",
            description=(
                "List schools with this name. '*' can be used for a case-insensitive "
                "wildcard search. (optional)"
            ),
            title="name",
        ),
    ] = None,
) -> ModelListResponse[SchoolModel]:
    query = (
        SearchQuery(where=_str_filter("name", name_filter, case_insensitive=True))
        if name_filter
        else None
    )
    logger.debug("v2 school search query: %r", query)
    if page is None:
        schools = list(await session.schools.search(query))
        schools.sort(key=lambda s: s.name)
        return ModelListResponse([await _school_to_model(s, request, session) for s in schools])
    found = await search_page(session.schools, query, page, lambda s: s.name)
    return page_response(
        request, found, [await _school_to_model(s, request, session) for s in found.items]
    )


@router.get("/{school_name}", response_model=SchoolModel)
async def school_get(
    request: Request,
    school_name: Annotated[
        str,
        Path(
            description="School (OU) with this name.",
            title="name",
        ),
    ],
    logger: Annotated[logging.Logger, Depends(get_logger)],
    session: Annotated[KelvinStorageSession, Depends(get_storage_session)],
    _kelvin_reader: Annotated[LdapUser, Depends(get_kelvin_reader)],
) -> SchoolModel:
    results = list(
        await session.schools.search(
            SearchQuery(where=Filter(field="name", op=Operator.EQ, value=school_name))
        )
    )
    if not results:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No school with name={school_name!r} found.",
        )
    logger.debug("v2 school get: %r", school_name)
    return await _school_to_model(results[0], request, session)


@router.head("/{school_name}")
async def school_exists(
    school_name: Annotated[
        str,
        Path(
            description="School (OU) with this name.",
            title="name",
        ),
    ],
    session: Annotated[KelvinStorageSession, Depends(get_storage_session)],
    _kelvin_reader: Annotated[LdapUser, Depends(get_kelvin_reader)],
) -> Response:
    results = list(
        await session.schools.search(
            SearchQuery(where=Filter(field="name", op=Operator.EQ, value=school_name)),
            limit=1,
        )
    )
    return Response(status_code=status.HTTP_200_OK if results else status.HTTP_404_NOT_FOUND)


async def school_create(
    school: SchoolCreateModel,
    request: Request,
    background_tasks: BackgroundTasks,
    alter_dhcpd_base: Optional[bool] = None,
    udm: UDM = Depends(udm_ctx),
    logger: logging.Logger = Depends(v1_get_logger),
    authenticated_user: LdapUser = Depends(get_kelvin_admin),
    writer: DirectWriter = Depends(get_direct_writer),
) -> SchoolModel:
    # The school's servers come from its DC host groups, separate objects whose
    # events fill them in later.
    return await writer.write_through(
        "school create",
        None,
        lambda: v1_school_create(
            school, request, background_tasks, alter_dhcpd_base, udm, logger, authenticated_user
        ),
        lambda result, _: writer.school_created(udm, dn=result.dn),
    )


# Set before the route is added: FastAPI reads the description from it then.
school_create.__doc__ = v1_school_create.__doc__

router.add_api_route(
    "/",
    school_create,
    methods=["POST"],
    status_code=status.HTTP_201_CREATED,
    response_model=SchoolModel,
)

search.__doc__ = v1_school_search.__doc__
school_get.__doc__ = v1_school_get.__doc__
school_exists.__doc__ = v1_school_exists.__doc__
