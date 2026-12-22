# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""ucsschool-objects — public API.

Import domain objects, the query DSL, exceptions, and the Manager port from
this top-level package. The concrete SQLAlchemy adapter managers live one
level deeper at ``ucsschool_objects.core.adapters.sqlalchemy`` and are
intentionally not promoted here — they are a wiring-time concern.

The ``database_models`` module is *internal*. It contains the SQLAlchemy ORM
models used by the adapters and is not part of the public API. Its contents
may change without notice.
"""

from ucsschool_objects.core.domain.entry_csn import validate_entry_csn
from ucsschool_objects.core.domain.errors import (
    CorelibError,
    EmptyAndClause,
    EmptyOrClause,
    EntityNotFound,
    InvalidAnyRelatedClause,
    InvalidEntryCSN,
    InvalidFilter,
    InvalidInFilter,
    InvalidJsonFilter,
    InvalidPatternFilter,
    InvalidRangeFilter,
    InvalidSearchAfter,
    InvalidUuidFilter,
    ReferenceNotFound,
    UnsupportedFilterField,
    UnsupportedFilterOperator,
    UnsupportedOperation,
    UnsupportedQueryExpression,
    UnsupportedSortField,
)
from ucsschool_objects.core.domain.load_spec import LoadSpec
from ucsschool_objects.core.domain.models import (
    UNLOADED,
    UNSET,
    Group,
    Role,
    School,
    SchoolMembership,
    UnloadedType,
    UnsetType,
    User,
)
from ucsschool_objects.core.domain.patch import track_changes
from ucsschool_objects.core.domain.ports.dn_mapper import DNIDMapper, ObjectType
from ucsschool_objects.core.domain.ports.manager import Manager
from ucsschool_objects.core.domain.ports.object_versions import ObjectVersion, ObjectVersions
from ucsschool_objects.core.domain.ports.pending_group_members import PendingGroupMembers
from ucsschool_objects.core.domain.ports.unit_of_work import (
    KelvinStorageSession,
    KelvinStorageSessionFactory,
)
from ucsschool_objects.core.domain.query import (
    And,
    AnyRelated,
    Filter,
    FilterInValue,
    FilterScalarValue,
    FilterValue,
    Not,
    Operator,
    Or,
    QueryExpr,
    SearchQuery,
    SortSpec,
    make_wildcard_filter,
)

__all__ = [
    # Domain entities
    "Group",
    "Role",
    "School",
    "SchoolMembership",
    "track_changes",
    "UNLOADED",
    "UnloadedType",
    "UNSET",
    "UnsetType",
    "User",
    # Query DSL
    "And",
    "AnyRelated",
    "Filter",
    "FilterInValue",
    "FilterScalarValue",
    "FilterValue",
    "LoadSpec",
    "Not",
    "Operator",
    "Or",
    "QueryExpr",
    "SearchQuery",
    "SortSpec",
    "make_wildcard_filter",
    # Exceptions
    "CorelibError",
    "EmptyAndClause",
    "EmptyOrClause",
    "EntityNotFound",
    "InvalidAnyRelatedClause",
    "InvalidEntryCSN",
    "InvalidFilter",
    "InvalidInFilter",
    "InvalidJsonFilter",
    "InvalidPatternFilter",
    "InvalidRangeFilter",
    "InvalidSearchAfter",
    "InvalidUuidFilter",
    "ReferenceNotFound",
    "UnsupportedFilterField",
    "UnsupportedFilterOperator",
    "UnsupportedOperation",
    "UnsupportedQueryExpression",
    "UnsupportedSortField",
    # Ports
    "KelvinStorageSession",
    "KelvinStorageSessionFactory",
    "Manager",
    "ObjectVersions",
    # Object versions
    "ObjectVersion",
    "PendingGroupMembers",
    "validate_entry_csn",
    # DN Mapping
    "DNIDMapper",
    "ObjectType",
]
