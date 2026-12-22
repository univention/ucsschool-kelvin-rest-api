# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""A v2 read right after a v2 write returns the written state, without waiting for the queue."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, cast

import pytest
import requests
from conftest import model_json

from ucsschool.kelvin.routers.v1.school import SchoolCreateModel
from ucsschool.kelvin.routers.v1.user import UserCreateModel
from udm_rest_client import UDM

pytestmark = pytest.mark.in_container

Retry = Callable[..., Awaitable[None]]


@pytest.fixture
def v2_only(api_version: str) -> None:
    if api_version != "v2":
        pytest.skip("Read-your-writes is a v2 feature.")


@pytest.fixture
def api(auth_header: dict[str, str], url_fragment: str, retry_http_502: Callable[..., Any]) -> Any:
    def _call(method: str, path: str, **kwargs: Any) -> requests.Response:
        return retry_http_502(
            getattr(requests, method),
            f"{url_fragment}/{path}",
            headers={"Content-Type": "application/json", **auth_header},
            **kwargs,
        )

    return _call


async def _school_in_kelvin_db(api: Any, retry_until_replicated: Retry, school: str) -> None:
    def _check() -> None:
        assert api("get", f"schools/{school}").status_code == 200

    await retry_until_replicated(_check)


@pytest.mark.asyncio
async def test_user_writes_are_read_back_at_once(
    v2_only: None,
    api: Any,
    retry_until_replicated: Retry,
    create_ou_using_python: Callable[[], Awaitable[str]],
    random_user_create_model: Callable[..., Awaitable[UserCreateModel]],
    random_name: Callable[[], str],
    schedule_delete_user_name_using_udm: Callable[[str], None],
    url_fragment: str,
) -> None:
    school = await create_ou_using_python()
    user = await random_user_create_model(
        school, roles=[f"{url_fragment}/roles/teacher"], school_classes={}, workgroups={}
    )
    assert user.name
    schedule_delete_user_name_using_udm(user.name)
    await _school_in_kelvin_db(api, retry_until_replicated, school)

    created = api("post", "users/", data=model_json(user))
    assert created.status_code == 201, created.text
    assert api("get", f"users/{user.name}").json() == created.json()

    patched = api("patch", f"users/{user.name}", json={"lastname": "Patched"})
    assert patched.status_code == 200, patched.text
    read = api("get", f"users/{user.name}").json()
    assert read["lastname"] == "Patched"
    assert read == patched.json()

    user.lastname = "Put"
    # The password history rejects the password of the create.
    # The fixture stores the password as plain text, see random_user_create_model.
    user.password = cast(Any, f"{user.password}-put")
    put = api("put", f"users/{user.name}", data=model_json(user))
    assert put.status_code == 200, put.text
    assert api("get", f"users/{user.name}").json()["lastname"] == "Put"

    new_name = random_name()
    schedule_delete_user_name_using_udm(new_name)
    renamed = api("patch", f"users/{user.name}", json={"name": new_name})
    assert renamed.status_code == 200, renamed.text
    assert api("get", f"users/{new_name}").json() == renamed.json()
    assert api("get", f"users/{user.name}").status_code == 404

    assert api("delete", f"users/{new_name}").status_code == 204
    assert api("get", f"users/{new_name}").status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("resource", ["classes", "workgroups"])
async def test_group_writes_are_read_back_at_once(
    v2_only: None,
    api: Any,
    retry_until_replicated: Retry,
    create_ou_using_python: Callable[[], Awaitable[str]],
    random_name: Callable[[], str],
    url_fragment: str,
    resource: str,
) -> None:
    school = await create_ou_using_python()
    await _school_in_kelvin_db(api, retry_until_replicated, school)
    name = random_name()
    attrs = {"name": name, "school": f"{url_fragment}/schools/{school}", "description": "created"}

    created = api("post", f"{resource}/", json=attrs)
    assert created.status_code == 201, created.text
    assert api("get", f"{resource}/{school}/{name}").json() == created.json()

    patched = api("patch", f"{resource}/{school}/{name}", json={"description": "patched"})
    assert patched.status_code == 200, patched.text
    assert api("get", f"{resource}/{school}/{name}").json()["description"] == "patched"

    put = api("put", f"{resource}/{school}/{name}", json={**attrs, "description": "put"})
    assert put.status_code == 200, put.text
    assert api("get", f"{resource}/{school}/{name}").json()["description"] == "put"

    new_name = random_name()
    renamed = api("patch", f"{resource}/{school}/{name}", json={"name": new_name})
    assert renamed.status_code == 200, renamed.text
    assert api("get", f"{resource}/{school}/{new_name}").status_code == 200
    assert api("get", f"{resource}/{school}/{name}").status_code == 404

    assert api("delete", f"{resource}/{school}/{new_name}").status_code == 204
    assert api("get", f"{resource}/{school}/{new_name}").status_code == 404


def _member_names(api: Any, resource: str, school: str, name: str) -> set[str]:
    response = api("get", f"{resource}/{school}/{name}")
    assert response.status_code == 200, response.text
    return {url.rstrip("/").rsplit("/", 1)[-1] for url in response.json()["users"]}


@pytest.mark.asyncio
async def test_membership_changes_of_a_user_are_read_back_at_once(
    v2_only: None,
    api: Any,
    retry_until_replicated: Retry,
    create_ou_using_python: Callable[[], Awaitable[str]],
    random_user_create_model: Callable[..., Awaitable[UserCreateModel]],
    random_name: Callable[[], str],
    schedule_delete_user_name_using_udm: Callable[[str], None],
    url_fragment: str,
) -> None:
    school = await create_ou_using_python()
    await _school_in_kelvin_db(api, retry_until_replicated, school)
    old_class, new_class, workgroup = random_name(), random_name(), random_name()
    for resource, name in (("classes", old_class), ("classes", new_class), ("workgroups", workgroup)):
        attrs = {"name": name, "school": f"{url_fragment}/schools/{school}"}
        assert api("post", f"{resource}/", json=attrs).status_code == 201
    user = await random_user_create_model(
        school,
        roles=[f"{url_fragment}/roles/student"],
        school_classes={school: [old_class]},
        workgroups={school: [workgroup]},
    )
    assert user.name
    schedule_delete_user_name_using_udm(user.name)

    created = api("post", "users/", data=model_json(user))
    assert created.status_code == 201, created.text
    read = api("get", f"users/{user.name}").json()
    assert read["school_classes"] == {school: [old_class]}
    assert read["workgroups"] == {school: [workgroup]}
    assert user.name in _member_names(api, "classes", school, old_class)
    assert user.name in _member_names(api, "workgroups", school, workgroup)

    moved = api(
        "patch",
        f"users/{user.name}",
        json={"school_classes": {school: [new_class]}, "workgroups": {}},
    )
    assert moved.status_code == 200, moved.text
    read = api("get", f"users/{user.name}").json()
    assert read["school_classes"] == {school: [new_class]}
    assert read["workgroups"] == {}
    assert user.name not in _member_names(api, "classes", school, old_class)
    assert user.name in _member_names(api, "classes", school, new_class)
    assert user.name not in _member_names(api, "workgroups", school, workgroup)


@pytest.mark.asyncio
async def test_a_created_school_is_read_back_at_once(
    v2_only: None,
    api: Any,
    docker_host_name: str,
    random_school_create_model: Callable[[], SchoolCreateModel],
    schedule_delete_ou_using_ssh: Callable[[str, str], None],
) -> None:
    school = random_school_create_model()
    schedule_delete_ou_using_ssh(school.name, docker_host_name)
    created = api("post", "schools/", json=school.model_dump())
    assert created.status_code == 201, created.text
    read = api("get", f"schools/{school.name}")
    assert read.status_code == 200
    assert read.json()["display_name"] == created.json()["display_name"]


@pytest.mark.asyncio
async def test_concurrent_writes_end_at_the_newest_state(
    v2_only: None,
    api: Any,
    retry_until_replicated: Retry,
    create_ou_using_python: Callable[[], Awaitable[str]],
    random_user_create_model: Callable[..., Awaitable[UserCreateModel]],
    schedule_delete_user_name_using_udm: Callable[[str], None],
    udm_kwargs: dict[str, Any],
    url_fragment: str,
) -> None:
    school = await create_ou_using_python()
    user = await random_user_create_model(
        school, roles=[f"{url_fragment}/roles/teacher"], school_classes={}, workgroups={}
    )
    assert user.name
    schedule_delete_user_name_using_udm(user.name)
    await _school_in_kelvin_db(api, retry_until_replicated, school)
    assert api("post", "users/", data=model_json(user)).status_code == 201

    responses = await asyncio.gather(
        *(
            asyncio.to_thread(api, "patch", f"users/{user.name}", json={"lastname": f"Last{i}"})
            for i in range(8)
        )
    )
    assert all(response.status_code == 200 for response in responses)
    async with UDM(**udm_kwargs) as udm:
        async for obj in udm.get("users/user").search(f"uid={user.name}"):
            lastname_in_ldap = obj.props.lastname
    assert api("get", f"users/{user.name}").json()["lastname"] == lastname_in_ldap
