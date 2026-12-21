# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from enum import Enum


class CorelibError(Exception):
    """Base exception for core library domain errors."""


class InvalidFilter(CorelibError):
    """Base exception for invalid query filter and sort expressions."""


class UnsupportedFilterField(InvalidFilter):
    """Raised when a filter references a field that the manager does not support."""

    field: str

    def __init__(self, field: str) -> None:
        self.field = field
        super().__init__(f"Unsupported field: {field!r}")


class UnsupportedSortField(InvalidFilter):
    """Raised when sorting is requested on an unsupported field."""

    field: str
    reason: str | None

    def __init__(self, field: str, reason: str | None = None) -> None:
        self.field = field
        self.reason = reason
        super().__init__(f"Unsupported sort field: {field!r}" + (f"; {reason}" if reason else ""))


class InvalidInFilter(InvalidFilter):
    """Raised when an IN filter receives a value it cannot match against."""

    field: str
    value: object

    def __init__(self, field: str, value: object, reason: str = "requires an iterable value") -> None:
        self.field = field
        self.value = value
        super().__init__(f"IN operator {reason} for field {field!r}; got {value!r}")


class InvalidJsonFilter(InvalidFilter):
    """Raised when a JSON field filter receives an untyped or unsupported value."""

    field: str
    value: object

    def __init__(self, field: str, value: object) -> None:
        self.field = field
        self.value = value
        super().__init__(
            f"Field {field!r} requires a string, integer, float or boolean value; got {value!r}"
        )


class InvalidUuidFilter(InvalidFilter):
    """Raised when a filter on a UUID column receives a malformed value."""

    field: str
    value: object

    def __init__(self, field: str, value: object) -> None:
        self.field = field
        self.value = value
        super().__init__(f"Field {field!r} requires a UUID value; got {value!r}")


class InvalidPatternFilter(InvalidFilter):
    """Raised when a pattern-matching filter receives a non-string value."""

    field: str
    value: object

    def __init__(self, field: str, value: object) -> None:
        self.field = field
        self.value = value
        super().__init__(f"Pattern operator requires a string value for field {field!r}; got {value!r}")


class InvalidRangeFilter(InvalidFilter):
    """Raised when a range operator is used with an unsupported field or value."""

    field: str
    operator: Enum
    value: object

    def __init__(self, field: str, operator: Enum, value: object) -> None:
        self.field = field
        self.operator = operator
        self.value = value
        operator_name = operator.name
        super().__init__(
            f"{operator_name} operator requires a numeric or date-like field and "
            f"non-null value for field {field!r}; got {value!r}"
        )


class UnsupportedFilterOperator(InvalidFilter):
    """Raised when a filter uses an operator the backend does not support."""

    field: str
    operator: object

    def __init__(self, field: str, operator: object) -> None:
        self.field = field
        self.operator = operator
        super().__init__(f"Unsupported operator {operator!r} for field {field!r}")


class UnsupportedNestedField(InvalidFilter):
    """Raised when a nested field query references an unsupported relationship or field."""

    nested_field: str
    root_relation: str
    allowed_relations: list[str]
    reason: str
    supported_fields: list[str]

    def __init__(
        self,
        nested_field: str,
        root_relation: str = "",
        allowed_relations: list[str] | None = None,
        reason: str = "",
        supported_fields: list[str] | None = None,
    ) -> None:
        self.nested_field = nested_field
        self.root_relation = root_relation
        self.allowed_relations = allowed_relations or []
        self.reason = reason
        self.supported_fields = supported_fields or []

        msg = f"Unsupported nested field: {nested_field!r}"
        if reason:
            msg += f" ({reason})"

        if supported_fields:
            msg += f". Supported fields: {', '.join(supported_fields)}"

        if root_relation and allowed_relations:
            msg += f". Unknown relation '{root_relation}'. Allowed: {', '.join(allowed_relations)}"

        super().__init__(msg)


class EmptyAndClause(InvalidFilter):
    """Raised when an And expression contains no clauses."""

    def __init__(self) -> None:
        super().__init__("AND query requires at least one clause")


class EmptyOrClause(InvalidFilter):
    """Raised when an Or expression contains no clauses."""

    def __init__(self) -> None:
        super().__init__("OR query requires at least one clause")


class InvalidSearchAfter(InvalidFilter):
    """Raised when ``search_after`` does not give one non-null value per sort field."""

    search_after: tuple[object, ...]
    sort_fields: tuple[str, ...]

    def __init__(self, search_after: tuple[object, ...], sort_fields: tuple[str, ...]) -> None:
        self.search_after = search_after
        self.sort_fields = sort_fields
        super().__init__(
            f"search_after requires one non-null value per sort field {list(sort_fields)!r};"
            f" got {list(search_after)!r}"
        )


class InvalidAnyRelatedClause(InvalidFilter):
    """Raised when an ``AnyRelated`` clause cannot be applied."""

    reason: str

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"Invalid AnyRelated clause: {reason}")


class UnsupportedQueryExpression(InvalidFilter):
    """Raised when a query contains a node that is not part of the query DSL."""

    expression: object

    def __init__(self, expression: object) -> None:
        self.expression = expression
        super().__init__(f"Unsupported query expression: {expression!r}")


class InvalidEntryCSN(CorelibError):
    """Raised when a value is not an LDAP ``entryCSN``."""

    value: str

    def __init__(self, value: str) -> None:
        self.value = value
        super().__init__(f"Invalid entryCSN: {value!r}")


class UnsupportedOperation(CorelibError):
    """Raised when a caller requests unsupported read/search behavior."""


class _NotFound(CorelibError):
    """Shared fields of the not-found errors; private so callers must pick one of the two."""

    object_type: str
    public_id: str

    def __init__(self, object_type: str, public_id: str, message: str) -> None:
        self.object_type = object_type
        self.public_id = public_id
        super().__init__(message)


class EntityNotFound(_NotFound):
    """Raised when the object addressed by public_id does not exist."""

    def __init__(self, object_type: str, public_id: str) -> None:
        super().__init__(
            object_type, public_id, f"{object_type} with public_id={public_id!r} was not found."
        )


class ReferenceNotFound(_NotFound):
    """Raised when an object written by create/modify references ones that do not exist.

    ``public_ids`` holds every missing reference, ``public_id`` the first of them.
    """

    public_ids: tuple[str, ...]

    def __init__(self, object_type: str, public_id: str, *more_public_ids: str) -> None:
        self.public_ids = (public_id, *more_public_ids)
        if more_public_ids:
            message = (
                f"Referenced {object_type} objects with public_ids={list(self.public_ids)!r}"
                " do not exist."
            )
        else:
            message = f"Referenced {object_type} with public_id={public_id!r} does not exist."
        super().__init__(object_type, public_id, message)
