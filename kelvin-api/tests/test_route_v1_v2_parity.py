# SPDX-FileCopyrightText: 2020-2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import os
import random
import time
from collections.abc import Awaitable
from functools import partial
from typing import Any, Callable, NamedTuple, Type, Union

import pytest
import requests

from ucsschool.importer.models.import_user import ImportUser
from ucsschool.lib.models.user import (
    LegalGuardian,
    SchoolAdmin,
    Staff,
    Student,
    Teacher,
    TeachersAndStaff,
    User,
)

pytestmark = pytest.mark.in_container

UserType = Type[Union[Staff, Student, Teacher, TeachersAndStaff, User]]
_Role = NamedTuple("Role", [("name", str), ("klass", UserType)])
USER_ROLES = [
    _Role("staff", Staff),
    _Role("student", Student),
    _Role("teacher", Teacher),
    _Role("legal_guardian", LegalGuardian),
    _Role("teacher_and_staff", TeachersAndStaff),
    _Role("school_admin", SchoolAdmin),
]
ALL_ROLE_NAMES = ["staff", "student", "teacher", "legal_guardian", "school_admin"]


def _make_base_urls() -> tuple[str, str]:
    host = os.environ["DOCKER_HOST_NAME"]
    return (
        f"http://{host}/ucsschool/kelvin/v1",
        f"http://{host}/ucsschool/kelvin/v2",
    )


def normalize_value(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return value.replace("/v1/", "/vX/").replace("/v2/", "/vX/")
    if isinstance(value, list):
        return sorted(normalize_value(v) for v in value)
    return value


def assert_responses_equal(v1_data: dict, v2_data: dict) -> None:
    for field, v1_val in v1_data.items():
        v2_val = v2_data.get(field)
        assert normalize_value(v1_val) == normalize_value(v2_val), (
            f"{field!r}: v1={v1_val!r} != v2={v2_val!r}"
        )


async def _retry_until_replicated(check: Callable[[], None], timeout: int = 60, interval: int = 2):
    """Repeat a fetch-and-compare until it passes or the deadline expires.

    The v2 cache is replicated asynchronously, so a request can return 200
    with results that do not yet match LDAP — e.g. a search missing a
    just-created object or still listing a just-deleted one. Status-based
    retries (``retry_until_synced``) cannot detect that, so retry on the
    comparison itself and let the last attempt's AssertionError surface.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            check()
            return
        except AssertionError:
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(interval)


def _assert_search_parity(
    v1_response: requests.Response, v2_response: requests.Response, label: str
) -> None:
    assert v1_response.status_code == 200, v1_response.reason
    assert v2_response.status_code == 200, v2_response.reason
    v1_items = {item["name"]: item for item in v1_response.json()}
    v2_items = {item["name"]: item for item in v2_response.json()}
    assert set(v1_items) == set(v2_items), (
        f"{label} sets differ: only in v1={set(v1_items) - set(v2_items)}, "
        f"only in v2={set(v2_items) - set(v1_items)}"
    )
    for name in v1_items:
        assert_responses_equal(v1_items[name], v2_items[name])


def _search_own_users(
    get: Callable[..., requests.Response],
    headers: dict[str, str],
    own_users: set[str],
    base_url: str,
    params: list[tuple[str, str]],
) -> dict[str, dict[str, Any]]:
    """Search users, keeping only the test's own: other tests' users on the system differ by chance."""
    response = get(requests.get, f"{base_url}/users/", headers=headers, params=params)
    assert response.status_code == 200, (response.reason, response.content)
    return {item["name"]: item for item in response.json() if item["name"] in own_users}


# ── Users ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_v1_v2_get_user_returns_same_output(
    auth_header,
    retry_http_502,
    create_ou_using_python,
    new_import_user,
    import_config,
):
    """V1 and V2 GET /users/{username} return equivalent data for the same user."""
    role: _Role = random.choice(USER_ROLES)
    school = await create_ou_using_python()
    user: ImportUser = await new_import_user(school, role.name)

    v1_url, v2_url = _make_base_urls()

    def _check() -> None:
        v1_response = retry_http_502(requests.get, f"{v1_url}/users/{user.name}", headers=auth_header)
        assert v1_response.status_code == 200, v1_response.reason
        v2_response = requests.get(f"{v2_url}/users/{user.name}", headers=auth_header)
        assert v2_response.status_code == 200, v2_response.reason
        assert_responses_equal(v1_response.json(), v2_response.json())

    await _retry_until_replicated(_check)


@pytest.mark.asyncio
async def test_v1_v2_search_users_returns_same_output(
    auth_header,
    retry_http_502,
    create_ou_using_python,
    new_school_users,
    import_config,
):
    """V1 and V2 GET /users/?school=… return equivalent data for every user."""
    school = await create_ou_using_python()
    await new_school_users(
        school,
        {"student": 2, "teacher": 2, "staff": 2},
        disabled=False,
    )

    v1_url, v2_url = _make_base_urls()

    def _check() -> None:
        v1_response = retry_http_502(
            requests.get, f"{v1_url}/users/", headers=auth_header, params={"school": school}
        )
        v2_response = requests.get(f"{v2_url}/users/", headers=auth_header, params={"school": school})
        _assert_search_parity(v1_response, v2_response, "User")

    await _retry_until_replicated(_check)


@pytest.mark.asyncio
async def test_v1_v2_search_users_by_ucsschool_roles_returns_same_output(
    auth_header: dict[str, str],
    retry_http_502: Callable[..., requests.Response],
    create_ou_using_python: Callable[..., Awaitable[str]],
    new_import_user: Callable[..., Awaitable[ImportUser]],
    create_exam_user: Callable[..., Awaitable[tuple[str, dict[str, Any]]]],
    import_config: object,
) -> None:
    """V1 and V2 GET /users/?ucsschool_roles=… return equivalent data, except for the
    roles without the context type "school" that only v1 searches and v2 rejects."""
    school_x = await create_ou_using_python(cache=False)
    school_y = await create_ou_using_python(cache=False)
    users = [
        await new_import_user(school_x, "teacher_and_staff"),
        await new_import_user(
            school_x,
            "teacher",
            schools=[school_x, school_y],
            ucsschool_roles=[f"school_admin:school:{school_y}"],
        ),
        await new_import_user(school_x, "student"),
    ]
    custom_role = f"myrole:mycontext:{school_x}"
    custom = await new_import_user(school_x, "staff", ucsschool_roles=[custom_role])
    _, exam_user = await create_exam_user(school_x)
    own_users = {user.name for user in users} | {custom.name, exam_user["username"]}

    v1_url, v2_url = _make_base_urls()
    combinations = [
        [f"teacher:school:{school_x}"],
        [f"teacher:school:{school_x}", f"staff:school:{school_x}"],
        [f"teacher:school:{school_x}", f"school_admin:school:{school_y}"],
        ["teacher:school:*"],
        [f"*:school:{school_x}"],
        [f"TEACHER:School:{school_x.upper()}"],
    ]
    cases = [
        [*(("ucsschool_roles", value) for value in values), *school]
        for values in combinations
        for school in ([], [("school", school_x)])
    ]

    search = partial(_search_own_users, retry_http_502, auth_header, own_users)

    def _check() -> None:
        for params in cases:
            v1_items = search(v1_url, params)
            v2_items = search(v2_url, params)
            assert set(v1_items) == set(v2_items), params
            for name in v1_items.keys() - {custom.name}:
                assert_responses_equal(v1_items[name], v2_items[name])
            assert exam_user["username"] not in v1_items
        custom_params = [("ucsschool_roles", custom_role)]
        assert set(search(v1_url, custom_params)) == {custom.name}
        v2_response = requests.get(f"{v2_url}/users/", headers=auth_header, params=custom_params)
        assert v2_response.status_code == 422, v2_response.text
        assert repr(custom_role) in v2_response.json()["detail"]

    await _retry_until_replicated(_check)


@pytest.mark.asyncio
async def test_v1_v2_search_users_by_roles_returns_same_output(
    auth_header: dict[str, str],
    retry_http_502: Callable[..., requests.Response],
    create_ou_using_python: Callable[..., Awaitable[str]],
    new_import_user: Callable[..., Awaitable[ImportUser]],
    create_exam_user: Callable[..., Awaitable[tuple[str, dict[str, Any]]]],
    import_config: object,
) -> None:
    """V1 and V2 GET /users/?roles=… return the same users for each set v1 accepts."""
    school_x = await create_ou_using_python(cache=False)
    school_y = await create_ou_using_python(cache=False)
    users = [await new_import_user(school_x, role.name) for role in USER_ROLES]
    users.append(await new_import_user(school_y, "school_admin", schools=[school_x, school_y]))
    _, exam_user = await create_exam_user(school_x)
    own_users = {user.name for user in users} | {exam_user["username"]}

    v1_url, v2_url = _make_base_urls()
    v1_sets = [
        ["student"],
        ["teacher"],
        ["staff"],
        ["staff", "teacher"],
        ["legal_guardian"],
        ["school_admin"],
    ]
    cases = [
        [*(("roles", role) for role in roles), *school]
        for roles in v1_sets
        for school in ([], [("school", school_x)])
    ]

    search = partial(_search_own_users, retry_http_502, auth_header, own_users)

    def _check() -> None:
        for params in cases:
            v1_items = search(v1_url, params)
            v2_items = search(v2_url, params)
            assert v1_items, params
            assert set(v1_items) == set(v2_items), params
            for name in v1_items:
                assert_responses_equal(v1_items[name], v2_items[name])
            assert exam_user["username"] not in v1_items
        assert search(v2_url, [("roles", "student"), ("roles", "teacher")]) == {}

    await _retry_until_replicated(_check)


# ── Schools ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_v1_v2_get_school_returns_same_output(
    auth_header,
    retry_http_502,
    create_ou_using_python,
):
    """V1 and V2 GET /schools/{name} return equivalent data for the same school."""
    school = await create_ou_using_python()
    v1_url, v2_url = _make_base_urls()

    def _check() -> None:
        v1_response = retry_http_502(requests.get, f"{v1_url}/schools/{school}", headers=auth_header)
        assert v1_response.status_code == 200, v1_response.reason
        v2_response = requests.get(f"{v2_url}/schools/{school}", headers=auth_header)
        assert v2_response.status_code == 200, v2_response.reason
        assert_responses_equal(v1_response.json(), v2_response.json())

    await _retry_until_replicated(_check)


@pytest.mark.asyncio
async def test_v1_v2_search_schools_returns_same_output(
    auth_header,
    retry_http_502,
    create_ou_using_python,
    random_ou_name,
):
    """V1 and V2 GET /schools/?name=… return equivalent data for every matching school."""
    common_name = random_ou_name()
    await create_ou_using_python(ou_name=f"{common_name}a")
    await create_ou_using_python(ou_name=f"{common_name}b")
    v1_url, v2_url = _make_base_urls()

    params = {"name": f"{common_name}*"}

    def _check() -> None:
        v1_response = retry_http_502(
            requests.get, f"{v1_url}/schools/", headers=auth_header, params=params
        )
        v2_response = requests.get(f"{v2_url}/schools/", headers=auth_header, params=params)
        _assert_search_parity(v1_response, v2_response, "School")

    await _retry_until_replicated(_check)


@pytest.mark.asyncio
async def test_v1_v2_head_school_returns_same_status(
    auth_header,
    retry_http_502,
    retry_until_synced,
    create_ou_using_python,
    random_ou_name,
):
    """V1 and V2 HEAD /schools/{name} return the same status code (200 or 404)."""
    school = await create_ou_using_python()
    nonexistent = random_ou_name()
    v1_url, v2_url = _make_base_urls()

    # Existing school: wait for Kelvin DB sync before asserting 200.
    v1_response = retry_http_502(requests.head, f"{v1_url}/schools/{school}", headers=auth_header)
    v2_response = await retry_until_synced(
        requests.head, f"{v2_url}/schools/{school}", headers=auth_header
    )
    assert v1_response.status_code == 200, f"v1 HEAD {school}: {v1_response.status_code}"
    assert v2_response.status_code == 200, f"v2 HEAD {school}: {v2_response.status_code}"

    # Nonexistent school: 404 is the expected final answer, do not retry on it.
    v1_response = retry_http_502(requests.head, f"{v1_url}/schools/{nonexistent}", headers=auth_header)
    v2_response = retry_http_502(requests.head, f"{v2_url}/schools/{nonexistent}", headers=auth_header)
    assert v1_response.status_code == 404, f"v1 HEAD {nonexistent}: {v1_response.status_code}"
    assert v2_response.status_code == 404, f"v2 HEAD {nonexistent}: {v2_response.status_code}"


# ── Roles ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("role_name", ALL_ROLE_NAMES)
async def test_v1_v2_get_role_returns_same_output(auth_header, retry_http_502, role_name):
    """V1 and V2 GET /roles/{name} return equivalent data for each built-in role."""
    v1_url, v2_url = _make_base_urls()

    def _check() -> None:
        v1_response = retry_http_502(requests.get, f"{v1_url}/roles/{role_name}", headers=auth_header)
        assert v1_response.status_code == 200, v1_response.reason
        v2_response = requests.get(f"{v2_url}/roles/{role_name}", headers=auth_header)
        assert v2_response.status_code == 200, v2_response.reason
        assert_responses_equal(v1_response.json(), v2_response.json())

    await _retry_until_replicated(_check)


@pytest.mark.asyncio
async def test_v1_v2_search_roles_returns_same_output(auth_header, retry_http_502):
    """V1 and V2 GET /roles/ return equivalent data for every role."""
    v1_url, v2_url = _make_base_urls()

    def _check() -> None:
        v1_response = retry_http_502(requests.get, f"{v1_url}/roles/", headers=auth_header)
        v2_response = requests.get(f"{v2_url}/roles/", headers=auth_header)
        _assert_search_parity(v1_response, v2_response, "Role")

    await _retry_until_replicated(_check)


# ── School Classes ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_v1_v2_get_school_class_returns_same_output(
    auth_header,
    retry_http_502,
    create_ou_using_python,
    new_school_class_using_lib,
):
    """V1 and V2 GET /classes/{school}/{name} return equivalent data for the same class."""
    school = await create_ou_using_python()
    _dn, attrs = await new_school_class_using_lib(school)
    class_name = attrs["name"]
    v1_url, v2_url = _make_base_urls()

    def _check() -> None:
        v1_response = retry_http_502(
            requests.get, f"{v1_url}/classes/{school}/{class_name}", headers=auth_header
        )
        assert v1_response.status_code == 200, v1_response.reason
        v2_response = requests.get(f"{v2_url}/classes/{school}/{class_name}", headers=auth_header)
        assert v2_response.status_code == 200, v2_response.reason
        assert_responses_equal(v1_response.json(), v2_response.json())

    await _retry_until_replicated(_check)


@pytest.mark.asyncio
async def test_v1_v2_search_school_classes_returns_same_output(
    auth_header,
    retry_http_502,
    create_ou_using_python,
    new_school_class_using_lib,
):
    """V1 and V2 GET /classes/?school=… return equivalent data for every class."""
    school = await create_ou_using_python()
    await new_school_class_using_lib(school)
    await new_school_class_using_lib(school)
    v1_url, v2_url = _make_base_urls()

    params = {"school": school}

    def _check() -> None:
        v1_response = retry_http_502(
            requests.get, f"{v1_url}/classes/", headers=auth_header, params=params
        )
        v2_response = requests.get(f"{v2_url}/classes/", headers=auth_header, params=params)
        _assert_search_parity(v1_response, v2_response, "Class")

    await _retry_until_replicated(_check)


# ── Workgroups ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_v1_v2_get_workgroup_returns_same_output(
    auth_header,
    retry_http_502,
    create_ou_using_python,
    new_workgroup_using_lib,
):
    """V1 and V2 GET /workgroups/{school}/{name} return equivalent data for the same workgroup."""
    school = await create_ou_using_python()
    _dn, attrs = await new_workgroup_using_lib(school)
    wg_name = attrs["name"]
    v1_url, v2_url = _make_base_urls()

    def _check() -> None:
        v1_response = retry_http_502(
            requests.get, f"{v1_url}/workgroups/{school}/{wg_name}", headers=auth_header
        )
        assert v1_response.status_code == 200, v1_response.reason
        v2_response = requests.get(f"{v2_url}/workgroups/{school}/{wg_name}", headers=auth_header)
        assert v2_response.status_code == 200, v2_response.reason
        assert_responses_equal(v1_response.json(), v2_response.json())

    await _retry_until_replicated(_check)


@pytest.mark.asyncio
async def test_v1_v2_search_workgroups_returns_same_output(
    auth_header,
    retry_http_502,
    create_ou_using_python,
    new_workgroup_using_lib,
):
    """V1 and V2 GET /workgroups/?school=… return equivalent data for every workgroup."""
    school = await create_ou_using_python()
    await new_workgroup_using_lib(school)
    await new_workgroup_using_lib(school)
    v1_url, v2_url = _make_base_urls()

    params = {"school": school}

    def _check() -> None:
        v1_response = retry_http_502(
            requests.get, f"{v1_url}/workgroups/", headers=auth_header, params=params
        )
        v2_response = requests.get(f"{v2_url}/workgroups/", headers=auth_header, params=params)
        _assert_search_parity(v1_response, v2_response, "Workgroup")

    await _retry_until_replicated(_check)
