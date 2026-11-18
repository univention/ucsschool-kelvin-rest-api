# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""Unit tests for the query the v2 user search builds from its parameters.

The filter tree is asserted directly; one test checks that the route passes the
parameters on, and the results are covered by the integration tests.
"""

import datetime
from collections.abc import Iterator, Sequence
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from ucsschool_objects import And, AnyRelated, Filter, Not, Operator, Or, SearchQuery

import ucsschool.kelvin.routers.v2.user
from ucsschool.kelvin.config import UDMMappingConfiguration
from ucsschool.kelvin.constants import URL_API_V2_PREFIX
from ucsschool.kelvin.main import app
from ucsschool.kelvin.routers.v1.role import SchoolUserRole
from ucsschool.kelvin.routers.v2._filters import ucsschool_role_filter
from ucsschool.kelvin.routers.v2.user import _build_query
from ucsschool.kelvin.service.dependency import check_db_compatibility, get_storage_session
from ucsschool.kelvin.token_auth import get_kelvin_reader


def _query(
    names: Sequence[str] | None,
    school: str | None = None,
    ucsschool_roles: Sequence[str] | None = None,
    roles: Sequence[SchoolUserRole] | None = None,
    birthday: datetime.date | None = None,
    expiration_date: datetime.date | None = None,
    disabled: bool | None = None,
) -> SearchQuery | None:
    return _build_query(
        school=school,
        name=names,
        ucsschool_roles=ucsschool_roles,
        roles=roles,
        firstname=None,
        lastname=None,
        email=None,
        record_uid=None,
        source_uid=None,
        birthday=birthday,
        expiration_date=expiration_date,
        disabled=disabled,
    )


def test_no_name_yields_no_query() -> None:
    assert _query(None) is None


def test_empty_values_are_ignored() -> None:
    """``?name=`` filtered nothing before the parameter accepted a list."""
    assert _query([""]) is None


def test_single_name_matches_case_insensitively() -> None:
    assert _query(["alice"]) == SearchQuery(
        where=Filter(field="name", op=Operator.IN_CI, value=("alice",))
    )


def test_several_names_share_one_set_lookup() -> None:
    """The point of the list: one comparison for all values, not one per value."""
    assert _query(["alice", "bob", "carol"]) == SearchQuery(
        where=Filter(field="name", op=Operator.IN_CI, value=("alice", "bob", "carol"))
    )


def test_wildcard_value_stays_a_pattern_match() -> None:
    assert _query(["ali*"]) == SearchQuery(
        where=Filter(field="name", op=Operator.MATCHES_CI, value="ali*")
    )


def test_wildcards_and_plain_values_are_combined() -> None:
    assert _query(["alice", "b*b"]) == SearchQuery(
        where=Or(
            clauses=(
                Filter(field="name", op=Operator.IN_CI, value=("alice",)),
                Filter(field="name", op=Operator.MATCHES_CI, value="b*b"),
            )
        )
    )


def test_names_combine_with_other_parameters() -> None:
    query = _query(["alice", "bob"], school="DEMOSCHOOL")

    assert query is not None
    assert isinstance(query.where, And)
    assert Filter(field="name", op=Operator.IN_CI, value=("alice", "bob")) in query.where.clauses


def _school_role(value: str) -> AnyRelated:
    return AnyRelated(Filter(field="school_roles", op=Operator.MATCHES_CI, value=value))


def _role_at_school(role: str, school: str) -> AnyRelated:
    return AnyRelated(
        And(
            clauses=(
                Filter(field="roles.name", op=Operator.MATCHES_CI, value=role),
                Filter(field="schools.name", op=Operator.MATCHES_CI, value=school),
            )
        )
    )


def test_single_ucsschool_role_matches_role_and_school_of_one_membership() -> None:
    assert _query(None, ucsschool_roles=["teacher:school:DEMOSCHOOL"]) == SearchQuery(
        where=_role_at_school("teacher", "DEMOSCHOOL")
    )


def test_all_ucsschool_roles_must_match() -> None:
    assert _query(None, ucsschool_roles=["teacher:school:DEMOSCHOOL", "staff:school:*"]) == SearchQuery(
        where=And(clauses=(_role_at_school("teacher", "DEMOSCHOOL"), _role_at_school("staff", "*")))
    )


def test_up_to_20_different_ucsschool_roles_are_accepted() -> None:
    values = [f"teacher:school:school{index}" for index in range(20)]

    query = _query(None, ucsschool_roles=[*values, *values])

    assert query is not None
    assert isinstance(query.where, And)
    assert len(query.where.clauses) == 20


def test_more_than_20_different_ucsschool_roles_are_rejected() -> None:
    with pytest.raises(HTTPException) as exc_info:
        _query(None, ucsschool_roles=[f"teacher:school:school{index}" for index in range(21)])

    assert exc_info.value.status_code == 422


@pytest.mark.parametrize(
    ("value", "role", "school"),
    [
        pytest.param("*:school:DEMOSCHOOL", "*", "DEMOSCHOOL", id="wildcard-role"),
        pytest.param("TEACHER:SCHOOL:demoschool", "TEACHER", "demoschool", id="case"),
        pytest.param("teacher:sch*:DEMO*", "teacher", "DEMO*", id="wildcard-context-type"),
        pytest.param("teacher:*:DEMOSCHOOL", "teacher", "DEMOSCHOOL", id="any-context-type"),
    ],
)
def test_ucsschool_role_with_three_parts_is_split(value: str, role: str, school: str) -> None:
    assert ucsschool_role_filter(value) == _role_at_school(role, school)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("", id="empty"),
        pytest.param("teacher*DEMOSCHOOL", id="wildcard-across-parts"),
        pytest.param("*", id="wildcard-only"),
        pytest.param("a:b:c:d", id="four-parts"),
    ],
)
def test_other_ucsschool_roles_match_the_whole_entry(value: str) -> None:
    assert ucsschool_role_filter(value) == _school_role(value)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("teacher:exam:DEMOSCHOOL", id="other-context-type"),
        pytest.param("teacher:ex*:DEMOSCHOOL", id="wildcard-other-context-type"),
        pytest.param("a:" + "*" * 300 + "z:b", id="many-wildcards-in-context-type"),
    ],
)
def test_ucsschool_roles_with_another_context_type_are_rejected(value: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _query(None, ucsschool_roles=["teacher:school:DEMOSCHOOL", value])

    assert exc_info.value.status_code == 422
    assert repr(value) in exc_info.value.detail


def test_ucsschool_roles_combine_with_other_parameters() -> None:
    query = _query(["alice"], school="DEMOSCHOOL", ucsschool_roles=["student:school:DEMOSCHOOL"])

    assert query is not None
    assert isinstance(query.where, And)
    assert _role_at_school("student", "DEMOSCHOOL") in query.where.clauses
    assert Filter(field="name", op=Operator.IN_CI, value=("alice",)) in query.where.clauses


def _role_membership_clause(role: str) -> AnyRelated:
    return AnyRelated(Filter(field="roles.name", op=Operator.EQ, value=role))


def _clauses(expr: object) -> set[object]:
    return set(expr.clauses) if isinstance(expr, And) else {expr}


@pytest.mark.parametrize(
    "roles,required,excluded",
    [
        (["teacher"], {"teacher"}, {"staff"}),
        (["staff"], {"staff"}, {"teacher"}),
        (["teacher", "staff"], {"teacher", "staff"}, set()),
        (["school_admin", "teacher"], {"school_admin", "teacher"}, {"staff"}),
        (["student", "student"], {"student"}, set()),
    ],
)
def test_roles_require_every_role_and_keep_teacher_and_staff_apart(
    roles: list[str], required: set[str], excluded: set[str]
) -> None:
    query = _query(None, roles=[SchoolUserRole(role) for role in roles])

    assert query is not None
    assert _clauses(query.where) == {_role_membership_clause(role) for role in required} | {
        Not(_role_membership_clause(role)) for role in excluded
    }


@pytest.fixture
def users_search(monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncMock]:
    config = UDMMappingConfiguration.model_construct(user=[])
    monkeypatch.setattr(ucsschool.kelvin.routers.v2.user, "UDM_MAPPING_CONFIG", config)
    storage = MagicMock()
    storage.users.search = AsyncMock(return_value=[])
    storage.session.execute = AsyncMock(return_value=MagicMock())
    overrides = {
        check_db_compatibility: lambda: True,
        get_kelvin_reader: lambda: MagicMock(),
        get_storage_session: lambda: storage,
    }
    app.dependency_overrides.update(overrides)
    yield storage.users.search
    for dependency in overrides:
        _ = app.dependency_overrides.pop(dependency)


def test_search_passes_ucsschool_roles_to_the_query(users_search: AsyncMock) -> None:
    params = {"ucsschool_roles": ["teacher:school:X", "staff:school:X"]}

    response = TestClient(app).get(f"{URL_API_V2_PREFIX}/users/", params=params)

    assert response.status_code == 200, response.text
    assert users_search.call_args.args[0] == SearchQuery(
        where=And(clauses=(_role_at_school("teacher", "X"), _role_at_school("staff", "X")))
    )


def test_search_passes_roles_to_the_query(users_search: AsyncMock) -> None:
    response = TestClient(app).get(f"{URL_API_V2_PREFIX}/users/", params={"roles": "teacher"})

    assert response.status_code == 200, response.text
    assert users_search.call_args.args[0] == SearchQuery(
        where=And(clauses=(_role_membership_clause("teacher"), Not(_role_membership_clause("staff"))))
    )


def test_search_rejects_unknown_roles(users_search: AsyncMock) -> None:
    response = TestClient(app).get(f"{URL_API_V2_PREFIX}/users/", params={"roles": "janitor"})

    assert response.status_code == 422, response.text
    users_search.assert_not_called()


def test_birthday_and_expiration_date_match_exactly() -> None:
    birthday, expiration_date = datetime.date(2010, 5, 1), datetime.date(2030, 7, 31)
    assert _query(None, birthday=birthday) == SearchQuery(
        where=Filter(field="birthday", op=Operator.EQ, value=birthday)
    )
    assert _query(None, expiration_date=expiration_date) == SearchQuery(
        where=Filter(field="expiration_date", op=Operator.EQ, value=expiration_date)
    )


@pytest.mark.parametrize(("disabled", "active"), [(True, False), (False, True)])
def test_disabled_filters_on_active(disabled: bool, active: bool) -> None:
    assert _query(None, disabled=disabled) == SearchQuery(
        where=Filter(field="active", op=Operator.EQ, value=active)
    )
