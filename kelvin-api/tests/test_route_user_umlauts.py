# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""
Integration test: username and email derived from the scheme's "<:umlauts>" command.
POSTs /users/ without a "name"; expected values were captured with unidecode 1.4.0
before the swap to text-unidecode and must not change.
"""

import json

import pytest
import requests
from conftest import _write_config, fake
from constants import MAPPED_UDM_PROPERTIES

pytestmark = pytest.mark.in_container

# Without a counter in the schemes, a user left behind by an aborted run would
# block every later run on the same host.
SUFFIX = fake.lexify("?????").lower()

# The email local part differs from the username where EmailHandler keeps what
# UsernameHandler strips: the apostrophe of "Ol'ga" survives in the email.
NAMES = [
    ("Müller", "Lüdenscheidt", "mueller.luedenscheidt", "mueller.luedenscheidt"),
    ("Łukasz", "Żółć", "lukasz.zolc", "lukasz.zolc"),
    ("Đorđe", "Ćirić", "dorde.ciric", "dorde.ciric"),
    ("Ştefan", "Ţurcanu", "stefan.turcanu", "stefan.turcanu"),
    ("Øystein", "Ærø", "oystein.aero", "oystein.aero"),
    ("Åsa", "Ångström", "asa.angstroem", "asa.angstroem"),
    ("Çağrı", "Şahin", "cagri.sahin", "cagri.sahin"),
    ("Nguyễn", "Văn Đức", "nguyen.vanduc", "nguyen.vanduc"),
    ("José", "Ñúñez", "jose.nunez", "jose.nunez"),
    ("François", "Lefèvre", "francois.lefevre", "francois.lefevre"),
    ("Johann", "Strauß", "johann.strauss", "johann.strauss"),
    ("Ольга", "Щукина", "olga.shchukina", "ol'ga.shchukina"),
    # text-unidecode transliterates "Ɂ" and "ꞌ" to "[?]", which EmailHandler would keep
    ("Ɂeni", "Moꞌo", "eni.moo", "eni.moo"),
    # text-unidecode transliterates "ẞ" to "Ss" (unidecode: "SS"); lowercasing hides it
    ("Max", "STRAUẞ", "max.strauss", "max.strauss"),
]

PASSWORD = "Umlauts!2026-Test-Pass"


@pytest.fixture(scope="module")
def umlauts_import_config(hosted_mail_domain: str, reset_import_config_module) -> str:
    """
    Write an import config whose email scheme uses "<:umlauts>".

    username_scheme() adds it to the username scheme; max_length=30 fits the longest name plus SUFFIX.
    """
    reset_import_config_module()
    _write_config(
        "user_import",
        mapped_udm_properties=MAPPED_UDM_PROPERTIES,
        maildomain=hosted_mail_domain,
        # student max_length otherwise derives from the UCR exam prefix
        # (default - len("exam-")) and would truncate the longest username
        username={"max_length": {"default": 30, "student": 30}},
        scheme={
            "record_uid": "<lastname>",
            "username": {"default": "<:lower><firstname>.<lastname>"},
            "email": "<:umlauts><firstname>.<lastname>@<maildomain>",
        },
    )
    return hosted_mail_domain


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("firstname", "lastname", "expected_name", "expected_email"),
    NAMES,
    ids=[n[2] for n in NAMES],
)
async def test_username_and_email_transliterated_from_scheme(
    auth_header,
    retry_http_502,
    url_fragment,
    create_ou_using_python,
    schedule_delete_user_name_using_kelvin,
    umlauts_import_config: str,
    firstname: str,
    lastname: str,
    expected_name: str,
    expected_email: str,
) -> None:
    school = await create_ou_using_python()
    school_url = f"{url_fragment}/schools/{school}"
    body = {
        "firstname": firstname,
        "lastname": f"{lastname}{SUFFIX}",
        "school": school_url,
        "schools": [school_url],
        "roles": [f"{url_fragment}/roles/student"],
        "password": PASSWORD,
    }
    response = retry_http_502(
        requests.post,
        f"{url_fragment}/users/",
        headers={"Content-Type": "application/json", **auth_header},
        data=json.dumps(body),
    )
    assert response.status_code == 201, f"{response.__dict__!r}"
    user = response.json()
    schedule_delete_user_name_using_kelvin(user["name"])
    assert user["name"] == f"{expected_name}{SUFFIX}"
    assert user["email"] == f"{expected_email}{SUFFIX}@{umlauts_import_config}"
