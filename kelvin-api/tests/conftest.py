# SPDX-FileCopyrightText: 2020-2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import base64
import datetime
import gc
import inspect
import json
import logging
import os
import random
import shutil
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Callable
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from tempfile import mkdtemp, mkstemp
from typing import Any, Dict, Iterable, List, Set, Tuple
from unittest.mock import patch

import factory
import jwt
import pytest
import requests
from constants import MAPPED_UDM_PROPERTIES
from faker import Faker
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from pydantic import BaseModel
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_delay,
    wait_fixed,
)
from uldap3 import UCSUser

import ucsschool.kelvin.config
import ucsschool.kelvin.constants
import ucsschool.lib.models.base
import ucsschool.lib.models.group
import ucsschool.lib.models.user
from ucsschool.importer.configuration import Configuration, ReadOnlyDict
from ucsschool.importer.models.import_user import ImportUser
from ucsschool.kelvin.constants import UDM_MAPPED_PROPERTIES_CONFIG_FILE
from ucsschool.kelvin.import_config import get_import_config
from ucsschool.kelvin.ldap import LdapUser
from ucsschool.kelvin.routers.v1.school import SchoolCreateModel
from ucsschool.kelvin.routers.v1.user import PasswordsHashes, UserCreateModel
from ucsschool.kelvin.token_auth import access_token_claims, create_access_token
from ucsschool.lib.models.user import User
from ucsschool.lib.models.utils import (
    env_or_ucr,
    uldap_admin_read_local,
    uldap_admin_read_primary,
)
from udm_rest_client import UDM, UdmObject
from univention.config_registry import ConfigRegistry

# handle RuntimeError: Directory '/kelvin/kelvin-api/static' does not exist
with patch("ucsschool.kelvin.constants.STATIC_FILES_PATH", "/tmp"):
    import ucsschool.kelvin.main


def model_json(model: BaseModel, **kwargs: Any) -> str:
    """The JSON a client sends for `model`; the test models hold plain-text passwords."""
    return json.dumps(jsonable_encoder(model.model_dump(**kwargs)))


@pytest.fixture
def retry_until_replicated():
    """Retry a fetch-and-assert block until it passes or a deadline expires.

    The v2 cache is populated asynchronously by the connector, so a read
    issued right after a write can return 200 with stale or missing data — a
    just-created object absent, a just-deleted one still present. Status-based
    retries (``retry_until_synced``) cannot see that, so retry on the
    assertions themselves and let the last attempt's AssertionError surface
    (``reraise=True``) with its diff.

    ``check`` may be sync or async; for v1 (synchronous LDAP) it passes on the
    first attempt and adds no delay.
    """

    async def _retry(check: Callable[[], Any], *, timeout: int = 60, interval: int = 2) -> None:
        async for attempt in AsyncRetrying(
            retry=retry_if_exception_type(AssertionError),
            stop=stop_after_delay(timeout),
            wait=wait_fixed(interval),
            reraise=True,
        ):
            with attempt:
                result = check()
                if inspect.isawaitable(result):
                    await result

    return _retry


@pytest.fixture(autouse=True)
def restore_garbage_collection():
    """Undo the process-wide GC tuning of each started lifespan, which would pile up frozen objects."""
    thresholds = gc.get_threshold()
    yield
    gc.unfreeze()
    gc.set_threshold(*thresholds)


@pytest.fixture
def client():
    """In-process API client with the ASGI lifespan run.

    Entering the TestClient context manager runs the lifespan, which
    populates ``app.state`` (the v2 storage session factory). v1 routes
    build their UDM connection per request and do not need this, but v2
    routes read the factory from ``app.state``. The v2 storage engine is
    async and bound to this client's event loop, so the same client must
    issue the requests — use this fixture instead of constructing
    ``TestClient(app)`` inline.
    """
    with TestClient(ucsschool.kelvin.main.app, base_url="http://test.server") as test_client:
        yield test_client


APP_ID = "ucsschool-kelvin-rest-api"
APP_BASE_PATH = Path("/var/lib/univention-appcenter/apps", APP_ID)
APP_CONFIG_BASE_PATH = APP_BASE_PATH / "conf"
CN_ADMIN_PASSWORD_FILE = APP_CONFIG_BASE_PATH / "cn_admin.secret"

KELVIN_CONFIG = {
    "active": Path("/var/lib/ucs-school-import/configs/kelvin.json"),
}

IMPORT_CONFIG = {
    "active": Path("/var/lib/ucs-school-import/configs/user_import.json"),
}
MAPPED_UDM_PROPERTIES_CONFIG = {
    "active": Path("/etc/ucsschool/kelvin/mapped_udm_properties.json"),
    "bak": Path(
        "/etc/ucsschool/kelvin/mapped_udm_properties.json.bak.{}".format(
            datetime.datetime.now().strftime("%Y-%m-%d_%H:%M:%S")
        )
    ),
}

# import fixtures from ucsschool.lib tests
# this also imports a fixture "event_loop()" that stabilizes async teardowns
pytest_plugins = ["ucsschool.lib.tests.conftest"]

fake = Faker()
logger = logging.getLogger("ucsschool")
logger.setLevel(logging.DEBUG)
logger = logging.getLogger("udm_rest_client")
logger.setLevel(logging.DEBUG)
logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)


@lru_cache(maxsize=1)
def ucr() -> ConfigRegistry:
    ucr = ConfigRegistry()
    ucr.load()
    return ucr


class SchoolCreateModelFactory(factory.Factory):
    class Meta:
        model = SchoolCreateModel

    name = factory.Faker("hostname", levels=0)
    display_name = factory.LazyAttribute(lambda o: f"displ name {o.name}")
    educational_servers = factory.LazyAttribute(lambda o: [f"edu{o.name[:10]}"])
    administrative_servers = factory.LazyAttribute(lambda o: [f"adm{o.name[:10]}"])
    class_share_file_server = factory.LazyAttribute(lambda o: o.educational_servers[0])
    home_share_file_server = factory.LazyAttribute(lambda o: o.educational_servers[0])


class SchoolClassFactory(factory.Factory):
    class Meta:
        model = ucsschool.lib.models.group.SchoolClass

    name = factory.LazyAttribute(lambda o: f"{o.school}-test.{fake.unique.user_name()}")
    school = factory.LazyFunction(lambda: fake.unique.user_name()[:10])
    description = factory.Faker("text", max_nb_chars=50)
    users = factory.List([])


class WorkGroupFactory(factory.Factory):
    class Meta:
        model = ucsschool.lib.models.group.WorkGroup

    name = factory.LazyAttribute(lambda o: f"{o.school}-test.{fake.unique.user_name()}")
    school = factory.LazyFunction(lambda: fake.unique.user_name()[:10])
    description = factory.Faker("text", max_nb_chars=50)
    users = factory.List([])
    email = None
    allowed_email_senders_users = []
    allowed_email_senders_groups = []


def pytest_addoption(parser):
    parser.addoption(
        "--api-version",
        action="store",
        default="both",
        choices=["v1", "v2", "both"],
        help="Which API version(s) to test: v1, v2, or both (default: both)",
    )


def pytest_generate_tests(metafunc):
    if "api_version" in metafunc.fixturenames:
        api_version_opt = metafunc.config.getoption("--api-version")
        if api_version_opt == "both":
            versions = ["v1", "v2"]
        else:
            versions = [api_version_opt]
        metafunc.parametrize("api_version", versions, scope="session")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """
    Outside the appcenter container, 'in_container' means skip.

    The marker is what the CI test jobs deselect with '-m "not in_container"',
    which keeps a test that cannot run there from writing a skipped result into
    the Allure report -- 1663 of them, against 144 real ones. Every other run
    needs the marker to mean something by itself: inside the container, where
    the nightly integration test drives this suite through 'univention-app
    shell', these tests run; outside it they have no domain to talk to and skip
    with a reason instead of failing.

    The other suite using the marker carries the same hook. A plugin at the
    repository root would be the obvious way to share it, but a 'conftest.py'
    there is imported by name from the performance tests under
    'ucs-test-ucsschool-kelvin', and would shadow the one they mean.
    """
    if CN_ADMIN_PASSWORD_FILE.exists():
        return
    skip = pytest.mark.skip(reason="Must run inside Docker container started by appcenter.")
    for item in items:
        if item.get_closest_marker("in_container"):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def udm_kwargs() -> Dict[str, Any]:
    with open(CN_ADMIN_PASSWORD_FILE, "r") as fp:
        cn_admin_password = fp.read().strip()
    host = env_or_ucr("ldap/server/name")
    return {
        "username": "cn=admin",
        "password": cn_admin_password,
        "url": f"https://{host}/univention/udm/",
    }


@contextmanager
def set_ucr_base():
    ucr_v_to_reset = []

    def _set_ucr(ucr_v, value):
        ucr().load()
        old_value = ucr().get(ucr_v)
        ucr_v_to_reset.append((ucr_v, old_value))
        ucr().update({ucr_v: value})
        ucr().save()
        restart_kelvin_api_server()

    yield _set_ucr

    ucr().load()
    for ucr_v, value in ucr_v_to_reset:
        ucr().update({ucr_v: value})
    ucr().save()
    restart_kelvin_api_server()


@pytest.fixture
def set_ucr():
    with set_ucr_base() as _set_ucr:
        yield _set_ucr


@pytest.fixture(scope="module")
def set_ucr_module():
    with set_ucr_base() as _set_ucr:
        yield _set_ucr


@pytest.fixture
def set_processes_to_one():
    """Set the number of worker processes to 1"""
    old_process_number = ucr().get("ucsschool/kelvin/processes")
    ucr().update({"ucsschool/kelvin/processes": "1"})
    ucr().save()
    restart_kelvin_api_server()
    yield
    ucr().update({"ucsschool/kelvin/processes": old_process_number})
    ucr().save()
    restart_kelvin_api_server()


@pytest.fixture(scope="session")
def api_version(request):
    """Parametrized via pytest_generate_tests and opts."""
    return request.param


def _url_fragment_for(host: str, api_version: str, scheme: str = "http") -> str:
    return f"{scheme}://{host}/ucsschool/kelvin/{api_version}"


@pytest.fixture(scope="session")
def url_fragment(api_version):
    return _url_fragment_for(os.environ["DOCKER_HOST_NAME"], api_version)


@pytest.fixture(scope="session")
def url_fragment_ip(api_version):
    addrinfo = socket.getaddrinfo(
        os.environ["DOCKER_HOST_NAME"],
        80,
        family=socket.AF_INET,
        proto=socket.IPPROTO_TCP,
    )
    ip = addrinfo[0][4][0]
    return _url_fragment_for(ip, api_version)


@pytest.fixture(scope="session")
def url_fragment_scrambled_hostname(api_version):
    hostname = os.environ["DOCKER_HOST_NAME"]
    res = "".join(random.choice((str.upper, str.lower))(char) for char in hostname)
    return _url_fragment_for(res, api_version)


@pytest.fixture(scope="session")
def url_fragment_https(api_version):
    return _url_fragment_for(os.environ["DOCKER_HOST_NAME"], api_version, scheme="https")


@pytest.fixture
def auth_header(get_access_token):
    token = get_access_token()
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def get_access_token(username: str = "Administrator", password: str = "univention") -> Callable[[], str]:
    """
    Returns a valid token for the ucsschool-id-connector HTTP-API.
    """
    access_token = None

    def _func() -> str:
        nonlocal access_token
        if (
            access_token
            and (jwt.decode(access_token, options={"verify_signature": False})["exp"] - time.time())
            > 100
        ):
            return access_token
        response = requests.post(
            url=f"http://{os.environ['DOCKER_HOST_NAME']}/ucsschool/kelvin/token",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=dict(username=username, password=password),
        )
        assert response.status_code == 200, f"{response.__dict__!r}"
        response_json = response.json()
        access_token = response_json["access_token"]
        return access_token

    return _func


@pytest.fixture
def generate_jwt():
    async def _generate_jwt(
        username: str,
        is_admin: bool,
        schools: Iterable[str],
        roles: Iterable[str],
        is_reader: bool = False,
    ) -> str:
        user = LdapUser(
            username=username,
            disabled=False,
            dn=f"uid={username}",
            kelvin_admin=is_admin,
            kelvin_reader=is_reader,
            attributes={"ucsschoolSchool": list(schools), "ucsschoolRole": list(roles)},
        )
        return await create_access_token(data=access_token_claims(user))

    return _generate_jwt


@pytest.fixture
def generate_auth_header(generate_jwt):
    async def _generate_auth_header(
        username: str,
        is_admin: bool = False,
        schools: Iterable[str] = (),
        roles: Iterable[str] = (),
        is_reader: bool = False,
    ):
        generated_token = await generate_jwt(username, is_admin, schools, roles, is_reader)
        return {"Authorization": f"Bearer {generated_token}"}

    return _generate_auth_header


@pytest.fixture
def setup_environ(monkeypatch):  # pragma: no cover
    """
    Monkey patch environment variables.
    Required for running unittests on outside Docker container (on developer
    machine).
    """
    if "DOCKER_HOST_NAME" not in os.environ:
        monkeypatch.setenv("DOCKER_HOST_NAME", "localhost")
    if "ldap_base" not in os.environ:
        monkeypatch.setenv("LDAP_BASE", "dc=foo,dc=bar")
    if "ldap_base" not in os.environ:
        monkeypatch.setenv("LDAP_HOSTDN", "localhost")
    if "ldap_base" not in os.environ:
        monkeypatch.setenv("LDAP_MASTER", "localhost")
    if "ldap_server_name" not in os.environ:
        monkeypatch.setenv("LDAP_SERVER_NAME", "localhost")
    if "ldap_server_port" not in os.environ:
        monkeypatch.setenv("LDAP_SERVER_PORT", "7389")


@pytest.fixture(scope="session")
def temp_dir_session():
    temp_dirs = []

    def _func(**mkdtemp_kwargs) -> Path:
        res = mkdtemp(**mkdtemp_kwargs)
        temp_dirs.append(res)
        return Path(res)

    yield _func

    for td in temp_dirs:
        shutil.rmtree(td)


@pytest.fixture
def temp_dir_func():
    temp_dirs = []

    def _func(**mkdtemp_kwargs) -> Path:
        res = mkdtemp(**mkdtemp_kwargs)
        temp_dirs.append(res)
        return Path(res)

    yield _func

    for td in temp_dirs:
        shutil.rmtree(td)


@pytest.fixture
def temp_file_func():
    temp_files: List[Path] = []

    def _func(**mkstemp_kwargs) -> Path:
        fd, res = mkstemp(**mkstemp_kwargs)
        os.close(fd)
        temp_files.append(Path(res))
        return Path(res)

    yield _func

    for tf in temp_files:
        try:
            tf.unlink()
        except FileNotFoundError:
            pass


@pytest.fixture
def random_name() -> Callable[[], str]:
    return fake.unique.first_name


@pytest.fixture
def random_school_create_model() -> Callable[[], SchoolCreateModel]:
    return SchoolCreateModelFactory


@pytest.fixture
def random_user_create_model(
    url_fragment,
    new_school_class_using_lib,
    new_workgroup_using_lib,
    udm_users_user_props,
    mail_domain,
):
    async def _create_random_user_data(ou_name: str, **kwargs) -> UserCreateModel:
        user_props = await udm_users_user_props(ou_name)
        try:
            school = kwargs.pop("school")
        except KeyError:
            school = f"{url_fragment}/schools/{ou_name}"
        try:
            schools = kwargs.pop("schools")
        except KeyError:
            schools = [school]
        try:
            school_classes = kwargs.pop("school_classes")
        except KeyError:
            if {url.split("/")[-1] for url in kwargs["roles"]} == {"staff"}:
                school_classes = {}
            else:
                sc_dn, sc_attr = await new_school_class_using_lib(ou_name)
                school_classes = {ou_name: [sc_attr["name"]]}
        try:
            workgroups = kwargs.pop("workgroups")
        except KeyError:
            wg_dn, wg_attr = await new_workgroup_using_lib(ou_name)
            workgroups = {ou_name: [wg_attr["name"]]}
        data: dict[str, object] = dict(
            email=f"{user_props['username']}mail{fake.pyint()}@{mail_domain}".lower(),
            record_uid=user_props["username"],
            source_uid="Kelvin",
            birthday=fake.date_of_birth(minimum_age=6, maximum_age=18).strftime("%Y-%m-%d"),
            expiration_date=fake.date_between(start_date="+1y", end_date="+10y").strftime("%Y-%m-%d"),
            disabled=random.choice([True, False]),
            name=user_props["username"],
            firstname=user_props["firstname"],
            lastname=user_props["lastname"],
            udm_properties={},
            school=school,
            schools=schools,
            school_classes=school_classes,
            workgroups=workgroups,
            password=fake.password(length=20),
        )
        for key, value in kwargs.items():
            data[key] = value
        res = UserCreateModel.model_validate(data)
        res.password = res.password.get_secret_value()
        return res

    return _create_random_user_data


@pytest.fixture
def create_random_users(
    auth_header,
    retry_http_502,
    random_user_create_model,
    schedule_delete_user_name_using_udm,
    url_fragment,
):
    async def _create_random_users(
        ou_name: str, roles: Dict[str, int], **data_kwargs
    ) -> List[UserCreateModel]:
        users = []
        if "school" not in data_kwargs:
            data_kwargs["school"] = f"{url_fragment}/schools/{ou_name}"
        for role, amount in roles.items():
            for _ in range(amount):
                if role == "teacher_and_staff":
                    roles_urls = [
                        f"{url_fragment}/roles/staff",
                        f"{url_fragment}/roles/teacher",
                    ]
                else:
                    roles_urls = [f"{url_fragment}/roles/{role}"]
                user_data = await random_user_create_model(ou_name, roles=roles_urls, **data_kwargs)
                response = retry_http_502(
                    requests.post,
                    f"{url_fragment}/users/",
                    headers={"Content-Type": "application/json", **auth_header},
                    data=model_json(user_data),
                )
                assert response.status_code == 201, f"{response.__dict__}"
                logger.debug(
                    "Created user %r (%r) with %r.",
                    user_data.name,
                    user_data.roles,
                    user_data.model_dump(),
                )
                users.append(user_data)
                schedule_delete_user_name_using_udm(user_data.name)
        return users

    return _create_random_users


@pytest.fixture
def create_exam_user(
    udm_kwargs,
    ldap_base,
    random_name,
    udm_users_user_props,
    schedule_delete_user_dn,
    wait_for_replication,
):
    async def _func(school: str, **school_user_kwargs) -> Tuple[str, Dict[str, Any]]:
        # Create the exam user directly under cn=examusers in a single create,
        # rather than creating a student and moving it. The connector then sees
        # exactly one exam-user create event (which it skips), with no
        # intermediate non-exam user that would be cached. There is no backing
        # regular user, which is fine in the kelvin test context.
        user = await udm_users_user_props(school, **school_user_kwargs)
        user["ucsschoolRole"] = [
            f"exam_user:school:{school}",
            f"exam_user:exam:{random_name()}-{school}",
        ]
        logger.debug("Creating exam user %r ...", user["username"])
        async with UDM(**udm_kwargs) as udm:
            udm_user: UdmObject = await udm.get("users/user").new()
            # ucsschoolStudent + ucsschoolExam: v1 excludes exam users via
            # (!(objectClass=ucsschoolExam)) in its user-type filter.
            udm_user.options.update({"ucsschoolStudent": True, "ucsschoolExam": True})
            udm_user.position = f"cn=examusers,ou={school},{ldap_base}"
            udm_user.props.update(user)
            udm_user.props.primaryGroup = f"cn=Domain Users {school},cn=groups,ou={school},{ldap_base}"
            udm_user.props.ucsschoolRecordUID = school_user_kwargs.get("record_uid", user["username"])
            udm_user.props.ucsschoolSourceUID = school_user_kwargs.get("source_uid", "Kelvin")
            udm_user.props.groups = list(user.get("groups", []))
            udm_user.props.groups.append(
                f"cn=OU{school.lower()}-Klassenarbeit,cn=ucsschool,cn=groups,{ldap_base}"
            )
            await udm_user.save()
            schedule_delete_user_dn(udm_user.dn)
            wait_for_replication(udm_user.dn)
        logger.debug("Done: %r", udm_user.dn)
        return udm_user.dn, user

    return _func


@pytest.fixture
def new_import_user(new_school_user, udm_kwargs):
    """Create a new import user using UDM."""

    async def _func(
        school: str,
        role: str,
        udm_properties: Dict[str, Any] = None,
        **school_user_kwargs,
    ) -> ImportUser:
        lib_user: User = await new_school_user(school, role, udm_properties, **school_user_kwargs)
        async with UDM(**udm_kwargs) as udm:
            user = await ImportUser.from_dn(lib_user.dn, school, udm)
            user.password = lib_user.password
            return user

    return _func


@pytest.fixture
def schedule_delete_user_name_using_kelvin(auth_header, retry_http_502, url_fragment):
    usernames = []

    def _func(username: str):
        usernames.append(username)

    yield _func

    for username in usernames:
        response = retry_http_502(
            requests.delete, f"{url_fragment}/users/{username}", headers=auth_header
        )
        assert response.status_code in (204, 404), response.reason
        if response.status_code == 204:
            logger.debug("Deleted user %r through Kelvin API.", username)
        else:
            logger.debug("User %r does not exist (anymore)", username)


@pytest.fixture
def schedule_delete_file():
    paths: List[Path] = []

    def _func(path: Path):
        paths.append(path)

    yield _func

    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


@pytest.fixture
def new_school_class_using_lib_obj():
    def _func(school: str, **kwargs) -> ucsschool.lib.models.group.SchoolClass:
        return SchoolClassFactory.build(school=school, **kwargs)

    return _func


@pytest.fixture
async def new_school_class_using_lib(ldap_base, new_school_class_using_lib_obj, udm_kwargs):
    """Create a new school class"""
    created_school_classes = []

    async def _func(school: str, **kwargs) -> Tuple[str, Dict[str, Any]]:
        sc: ucsschool.lib.models.group.SchoolClass = new_school_class_using_lib_obj(school, **kwargs)
        assert sc.name.startswith(f"{sc.school}-")

        async with UDM(**udm_kwargs) as udm:
            success = await sc.create(udm)
            assert success
            created_school_classes.append(sc.dn)
            logger.debug("Created new SchoolClass: %r", sc)

        return sc.dn, sc.to_dict()

    yield _func

    async with UDM(**udm_kwargs) as udm:
        for dn in created_school_classes:
            try:
                obj = await ucsschool.lib.models.group.SchoolClass.from_dn(dn, None, udm)
            except ucsschool.lib.models.base.NoObject:
                logger.debug("SchoolClass %r does not exist (anymore).", dn)
                continue
            await obj.remove(udm)
            logger.debug("Deleted SchoolClass %r through UDM.", dn)


@pytest.fixture
def new_workgroup_using_lib_obj():
    def _func(school: str, **kwargs) -> ucsschool.lib.models.group.WorkGroup:
        return WorkGroupFactory.build(school=school, **kwargs)

    return _func


@pytest.fixture
async def new_workgroup_using_lib(ldap_base, new_workgroup_using_lib_obj, udm_kwargs):
    """Create a new school workgroup"""
    created_workgroups = []

    async def _func(school: str, **kwargs) -> Tuple[str, Dict[str, Any]]:
        wg: ucsschool.lib.models.group.WorkGroup = new_workgroup_using_lib_obj(school, **kwargs)
        assert wg.name.startswith(f"{wg.school}-")

        async with UDM(**udm_kwargs) as udm:
            success = await wg.create(udm)
            assert success
            created_workgroups.append(wg.dn)
            logger.debug("Created new WorkGroup: %r", wg)

        return wg.dn, wg.to_dict()

    yield _func

    async with UDM(**udm_kwargs) as udm:
        for dn in created_workgroups:
            try:
                obj = await ucsschool.lib.models.group.WorkGroup.from_dn(dn, None, udm)
            except ucsschool.lib.models.base.NoObject:
                logger.debug("WorkGroup %r does not exist (anymore).", dn)
                continue
            await obj.remove(udm)
            logger.debug("Deleted WorkGroup %r through UDM.", dn)


def _gunicorn_worker_pids() -> Set[int]:
    """PIDs of the gunicorn worker processes (children of the master, PID 1)."""
    pids = set()
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            stat = (proc / "stat").read_text()
            cmdline = (proc / "cmdline").read_bytes()
        except OSError:
            continue  # process exited while iterating
        # ppid is the second field after the parenthesized comm
        ppid = int(stat.rsplit(")", 1)[1].split()[1])
        if ppid == 1 and b"gunicorn" in cmdline:
            pids.add(int(proc.name))
    return pids


def restart_kelvin_api_server() -> None:
    logger.debug("Reloading Kelvin API server...")
    old_workers = _gunicorn_worker_pids()
    # Send HUP signal to gunicorn master process to reload workers
    subprocess.check_call(["kill", "-HUP", "1"])

    # The reload is graceful: old workers keep serving until they exit, so a
    # 200 response may come from a worker that still holds the previous
    # configuration. Wait until every pre-reload worker is gone before
    # checking that the service is ready.
    deadline = time.time() + 120
    while True:
        time.sleep(0.5)
        remaining = _gunicorn_worker_pids() & old_workers
        if remaining:
            if time.time() > deadline:
                raise RuntimeError(f"Gunicorn workers {sorted(remaining)} still alive 120s after HUP.")
            continue
        response = requests.get(url=f"http://{os.environ['DOCKER_HOST_NAME']}/ucsschool/kelvin/docs")
        if response.status_code == 200:
            break


@pytest.fixture(scope="module")
def restart_kelvin_api_server_module():
    def _restart():
        restart_kelvin_api_server()

    return _restart


@pytest.fixture(scope="session")
def restart_kelvin_api_server_session():
    def _restart():
        restart_kelvin_api_server()

    return _restart


@pytest.fixture
def put_away_mapped_udm_properties_test_config():
    backup_fn = f"{UDM_MAPPED_PROPERTIES_CONFIG_FILE}.fixture_backup"
    if os.path.exists(UDM_MAPPED_PROPERTIES_CONFIG_FILE):
        shutil.move(UDM_MAPPED_PROPERTIES_CONFIG_FILE, backup_fn)

    yield
    if os.path.exists(UDM_MAPPED_PROPERTIES_CONFIG_FILE):
        os.remove(UDM_MAPPED_PROPERTIES_CONFIG_FILE)
    if os.path.exists(backup_fn):
        shutil.move(backup_fn, UDM_MAPPED_PROPERTIES_CONFIG_FILE)


@pytest.fixture(scope="session")
def mapped_udm_properties_test_config(restart_kelvin_api_server_session):
    def _func():
        if not ucsschool.kelvin.constants.CN_ADMIN_PASSWORD_FILE.exists():
            # not in Docker container
            return
        if MAPPED_UDM_PROPERTIES_CONFIG["active"].exists():
            shutil.move(
                MAPPED_UDM_PROPERTIES_CONFIG["active"],
                MAPPED_UDM_PROPERTIES_CONFIG["bak"],
            )

        config = {
            "school": ["description", "userPath"],
            "school_class": ["mailAddress", "gidNumber"],
            "workgroup": ["gidNumber"],  # already maps 'mailAddress' as 'email'
            "user": [
                "description",
                "displayName",
                "e-mail",
                "employeeType",
                "gidNumber",
                "organisation",
                "phone",
                "title",
                "uidNumber",
            ],
        }

        with open(MAPPED_UDM_PROPERTIES_CONFIG["active"], "w") as fd:
            json.dump(config, fd, indent=4)

        restart_kelvin_api_server_session()

    yield _func

    if MAPPED_UDM_PROPERTIES_CONFIG["bak"].exists():
        shutil.move(MAPPED_UDM_PROPERTIES_CONFIG["bak"], MAPPED_UDM_PROPERTIES_CONFIG["active"])


@pytest.fixture(scope="session")
def setup_mapped_udm_properties_config(mapped_udm_properties_test_config):
    mapped_udm_properties_test_config()


@pytest.fixture(autouse=True)
def _backup_and_restore_configs():
    backups = {}
    for name, cfg in (("user_import", IMPORT_CONFIG), ("kelvin", KELVIN_CONFIG)):
        active = cfg["active"]
        if active.exists():
            _, tmp = mkstemp()
            shutil.copy(active, tmp)
            backups[name] = (active, Path(tmp))

    yield

    import_config_changed = False
    server_restart_needed = False
    for name, (active, tmp) in backups.items():
        current = active.read_bytes() if active.exists() else b""
        if current != tmp.read_bytes():
            shutil.copy(tmp, active)
            server_restart_needed = True
            if name == "user_import":
                import_config_changed = True
        tmp.unlink()

    if import_config_changed:
        reset_import_config_base()()
    if server_restart_needed:
        restart_kelvin_api_server()


def _write_config(config_type: str, **kwargs) -> None:  # noqa: C901
    target_configuration = {"user_import": IMPORT_CONFIG, "kelvin": KELVIN_CONFIG}[config_type]
    if not ucsschool.kelvin.constants.CN_ADMIN_PASSWORD_FILE.exists():
        # not in Docker container
        return
    if target_configuration["active"].exists():
        with open(target_configuration["active"], "r") as fp:
            config = json.load(fp)
        restart = False
        for k, v in kwargs.items():
            if isinstance(v, list):
                if not set(v).issubset(set(config.get(k, []))):
                    restart = True
                    break
            else:
                if config.get(k) != v:
                    restart = True
                    break
        if not restart:
            logger.debug("Import config already contains %r -> not restarting server.", kwargs)
            return
        config.update(kwargs)
    else:
        config = dict(kwargs)
    with open(target_configuration["active"], "w") as fp:
        json.dump(config, fp, indent=4)
    logger.debug("Wrote config to %s: %r", target_configuration["active"], config)
    restart_kelvin_api_server()


@pytest.fixture
def add_to_config():  # noqa: C901
    def _func(config_type, **kwargs) -> None:
        _write_config(config_type, **kwargs)

    yield _func


@pytest.fixture
def add_to_import_config(add_to_config):  # noqa: C901
    def _func(**kwargs):
        add_to_config("user_import", **kwargs)

    yield _func


@pytest.fixture
def add_to_kelvin_config(add_to_config):  # noqa: C901
    def _func(**kwargs):
        add_to_config("kelvin", **kwargs)

    yield _func


@pytest.fixture(scope="module")
def setup_import_config(reset_import_config_module) -> None:
    reset_import_config_module()
    _write_config(
        "user_import",
        mapped_udm_properties=MAPPED_UDM_PROPERTIES,
        scheme={
            "record_uid": "<lastname>",
            "username": {"default": "<:lower>test.<firstname>[:2].<lastname>[:3]"},
        },
    )


@pytest.fixture(scope="module")
async def hosted_mail_domain(ldap_base, set_ucr_module, udm_kwargs) -> AsyncIterator[str]:
    """Create a random hosted mail domain, yield its name, and remove it afterwards."""
    domain_name = ucr().get("domainname", "ucs.test")
    # mailPrimaryAddress lowercases the domain part, so the yielded domain
    # must be lowercase for verbatim assertions on generated email addresses
    mail_domain = f"{''.join(fake.random_letters())}.{domain_name}".lower()
    async with UDM(**udm_kwargs) as udm:
        udm_domain: UdmObject = await udm.get("mail/domain").new()
        udm_domain.position = f"cn=domain,cn=mail,{ldap_base}"
        udm_domain.props.name = mail_domain
        await udm_domain.save()
        mail_domain_dn = udm_domain.dn

    mail_domains = set(ucr().get("mail/hosteddomains", "").split()) | {mail_domain}
    set_ucr_module("mail/hosteddomains", " ".join(mail_domains))

    yield mail_domain

    async with UDM(**udm_kwargs) as udm:
        udm_domain: UdmObject = await udm.get("mail/domain").get(mail_domain_dn)
        await udm_domain.delete()


@pytest.fixture(scope="module")
def setup_import_config_for_mail(hosted_mail_domain: str, reset_import_config_module) -> None:
    """Prepare an import config with an email scheme on a fresh mail domain."""
    reset_import_config_module()
    _write_config(
        "user_import",
        mapped_udm_properties=MAPPED_UDM_PROPERTIES,
        maildomain=hosted_mail_domain,
        scheme={
            "record_uid": "<lastname>",
            "username": {"default": "<:lower>test.<firstname>[:2].<lastname>[:3]"},
            "email": "<firstname>[:3].<lastname>@<maildomain>",
        },
    )


@pytest.fixture(scope="module")
def import_config(setup_import_config) -> ReadOnlyDict:
    # setup_import_config() is already executed before collecting by setup.cfg
    config = get_import_config()
    assert set(MAPPED_UDM_PROPERTIES).issubset(set(config.get("mapped_udm_properties", [])))
    assert "username" in config.get("scheme", {})
    return config


@pytest.fixture(scope="module")
def import_config_for_mail(setup_import_config_for_mail) -> ReadOnlyDict:
    # setup_import_config_for_mail() is already executed before collecting by setup.cfg
    config = get_import_config()
    assert set(MAPPED_UDM_PROPERTIES).issubset(set(config.get("mapped_udm_properties", [])))
    assert "username" in config.get("scheme", {})
    assert "email" in config.get("scheme", {})
    assert "maildomain" in config
    return config


def reset_import_config_base():
    def _func() -> None:
        ucsschool.kelvin.import_config._ucs_school_import_framework_initialized = False
        ucsschool.kelvin.import_config._ucs_school_import_framework_error = None
        Configuration._instance = None
        if "__wrapped__" in ucsschool.kelvin.config.UDM_MAPPING_CONFIG.__dict__:
            # UDM_MAPPING_CONFIG is a lazy_object_proxy.Proxy
            # deleting __wrapped__ marks the object as unresolved and the config is reloaded on next use
            del ucsschool.kelvin.config.UDM_MAPPING_CONFIG.__wrapped__

    return _func


@pytest.fixture
def reset_import_config():
    return reset_import_config_base()


@pytest.fixture(scope="module")
def reset_import_config_module():
    return reset_import_config_base()


@pytest.fixture
def check_password():
    async def _func(bind_dn: str, bind_pw: str) -> None:
        on_primary = env_or_ucr("server/role") == "master"
        uldap = uldap_admin_read_primary() if not on_primary else uldap_admin_read_local()
        UCSUser.test_bind(ldap=uldap, dn=bind_dn, password=bind_pw)
        logger.debug("Login success.")

    return _func


@pytest.fixture
def password_hash(check_password, create_ou_using_python, new_udm_user):
    async def _func(password: str = None) -> Tuple[str, PasswordsHashes]:
        password = password or fake.password(length=20)
        ou = await create_ou_using_python()
        user_dn, user = await new_udm_user(
            ou,
            "student",
            disabled=False,
            password=password,
            school_classes={},
            workgroups={},
        )
        on_primary = env_or_ucr("ldap/server/type") == "master"
        uldap = uldap_admin_read_primary() if not on_primary else uldap_admin_read_local()
        await check_password(user_dn, password)
        # get hashes of user2
        search_filter = f"(uid={user['username']})"
        attributes = [
            "userPassword",
            "sambaNTPassword",
            "krb5Key",
            "krb5KeyVersionNumber",
            "sambaPwdLastSet",
        ]
        ldap_results = uldap.search(search_filter=search_filter, attributes=attributes)
        if len(ldap_results) == 1:
            ldap_result = ldap_results[0]
        else:
            raise RuntimeError(
                f"More than 1 result when searching LDAP with filter {search_filter!r}: "
                f"{ldap_results!r}."
            )
        user_password = ldap_result["userPassword"].value
        if not isinstance(user_password, list):
            user_password = [user_password]
        user_password = [pw.decode("ascii") for pw in user_password]
        krb_5_key = [base64.b64encode(v).decode("ascii") for v in ldap_result["krb5Key"].value]
        return password, PasswordsHashes(
            user_password=user_password,
            samba_nt_password=ldap_result["sambaNTPassword"].value,
            krb_5_key=krb_5_key,
            krb5_key_version_number=ldap_result["krb5KeyVersionNumber"].value,
            samba_pwd_last_set=ldap_result["sambaPwdLastSet"].value,
        )

    return _func


@pytest.fixture(scope="session")
def retry_until_synced():
    async def _func(
        request_method: Callable[..., requests.Response],
        *args,
        timeout: int = 50,
        retry_statuses: tuple = (404, 502),
        **kwargs,
    ) -> requests.Response:
        deadline = time.monotonic() + timeout
        while True:
            response = request_method(*args, **kwargs)
            if response.status_code not in retry_statuses or time.monotonic() >= deadline:
                return response
            await asyncio.sleep(2)

    return _func


@pytest.fixture(scope="session")
def log_http_502():
    msgs = []
    log_file = "/tmp/http502.log"

    def _func(caller, func, args, kwargs):
        msg = (
            f"=> HTTP 502 in {caller}() by request.{func}({', '.join(repr(a) for a in args)}, "
            f"{', '.join(f'{k!r}={v!r}' for k, v in kwargs.items())})"
        )
        logger.debug(msg)
        msgs.append(msg)

    yield _func

    if not msgs:
        return
    logger.debug(" *** HTTP 502: %d times, see %r. ***", len(msgs), log_file)
    with open(log_file, "w") as fp:
        fp.write("\n".join(msgs))


@pytest.fixture
def retry_http_502(log_http_502) -> Callable[..., requests.Response]:
    def _func(request_method: Callable[..., requests.Response], *args, **kwargs) -> requests.Response:
        retries = 5
        while retries > 0:
            response = request_method(*args, **kwargs)
            if response.status_code == 502:
                caller = inspect.stack()[1].function
                log_http_502(caller, request_method.__name__, args, kwargs)
                retries -= 1
                time.sleep(2)
                continue
            return response

    return _func
