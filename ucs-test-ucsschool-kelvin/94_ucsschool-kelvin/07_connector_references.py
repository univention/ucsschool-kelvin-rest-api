#!/usr/share/ucs-test/runner /usr/bin/pytest-3 -l -v
## -*- coding: utf-8 -*-
## desc: the Kelvin connector links references to users it learns about later
## tags: [ucs_school_kelvin]
## exposure: dangerous
## packages: []
## bugs: []

# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""
Provisioning delivers events in order, so a referenced user that the connector doesn't know yet
is made as a user without ``ucsschoolRole``, which the connector skips, and promoted later.
"""

from typing import Any
from urllib.parse import urljoin

import pytest
import requests

from univention.testing.ucsschool.kelvin_api import API_ROOT_URL_V2, retry_until_replicated
from univention.udm import UDM


def _v2_get(path: str, auth_header: dict[str, str]) -> dict[str, Any]:
    response = requests.get(urljoin(API_ROOT_URL_V2, path), headers=auth_header)
    assert response.status_code == 200, (path, response.status_code, response.text)
    return response.json()


def _names(urls: list[str]) -> list[str]:
    return sorted(url.rstrip("/").rsplit("/", 1)[-1] for url in urls)


def _wait_for_v2(path: str, field: str, expected: list[str], auth_header: dict[str, str]) -> None:
    def check() -> None:
        assert _names(_v2_get(path, auth_header)[field]) == expected

    retry_until_replicated(check, timeout=60, interval=2)


def _set_reference(lo: Any, dn: str, attribute: str, reference_dn: str) -> None:
    """Write the reference straight into LDAP; UDM hooks reject role-less users
    and would re-add the reverse value already present on the other side."""
    lo.modify(dn, [(attribute, None, [reference_dn.encode("utf-8")])])


def _promote(dn: str, ou_name: str, option: str, role: str, **references: str) -> None:
    """Turn a user without ``ucsschoolRole`` into a school user that references ``references``."""
    user = UDM.admin().version(1).get("users/user").get(dn)
    user.options.append(option)
    user.props.school = [ou_name]
    user.props.ucsschoolRole = ["{}:school:{}".format(role, ou_name)]
    for prop, reference in references.items():
        current = getattr(user.props, prop) or []
        if reference not in current:
            setattr(user.props, prop, current + [reference])
    user.save()


@pytest.mark.parametrize("operation", ["create", "modify"])
def test_class_member_is_linked_once_the_member_becomes_a_school_user(auth_header, schoolenv, operation):
    ou_name, _ = schoolenv.create_ou(name_edudc=schoolenv.ucr.get("hostname"))
    member_name, member_dn = schoolenv.create_global_user()
    class_name, class_dn = schoolenv.create_school_class(
        ou_name, users=[member_dn] if operation == "create" else []
    )
    class_path = "classes/{}/{}".format(ou_name, class_name[len(ou_name) + 1 :])
    if operation == "modify":
        _wait_for_v2(class_path, "users", [], auth_header)
        group = UDM.admin().version(1).get("groups/group").get(class_dn)
        group.props.users.append(member_dn)
        group.save()
    _wait_for_v2(class_path, "users", [], auth_header)

    _promote(member_dn, ou_name, "ucsschoolStudent", "student", groups=class_dn)

    _wait_for_v2(class_path, "users", [member_name], auth_header)


@pytest.mark.parametrize("operation", ["create", "modify"])
def test_legal_guardian_is_linked_once_the_guardian_becomes_a_school_user(
    auth_header, schoolenv, operation
):
    ou_name, _ = schoolenv.create_ou(name_edudc=schoolenv.ucr.get("hostname"))
    guardian_name, guardian_dn = schoolenv.create_global_user()
    student_name, student_dn = schoolenv.create_student(ou_name)
    student_path = "users/{}".format(student_name)
    if operation == "modify":
        _wait_for_v2(student_path, "legal_guardians", [], auth_header)
    _set_reference(schoolenv.lo, student_dn, "ucsschoolLegalGuardian", guardian_dn)
    _wait_for_v2(student_path, "legal_guardians", [], auth_header)

    _promote(guardian_dn, ou_name, "ucsschoolLegalGuardian", "legal_guardian")
    _set_reference(schoolenv.lo, guardian_dn, "ucsschoolLegalWard", student_dn)

    _wait_for_v2(student_path, "legal_guardians", [guardian_name], auth_header)


@pytest.mark.parametrize("operation", ["create", "modify"])
def test_legal_ward_is_linked_once_the_ward_becomes_a_school_user(auth_header, schoolenv, operation):
    ou_name, _ = schoolenv.create_ou(name_edudc=schoolenv.ucr.get("hostname"))
    ward_name, ward_dn = schoolenv.create_global_user()
    guardian_name, guardian_dn = schoolenv.create_legal_guardian(ou_name)
    guardian_path = "users/{}".format(guardian_name)
    if operation == "modify":
        _wait_for_v2(guardian_path, "legal_wards", [], auth_header)
    _set_reference(schoolenv.lo, guardian_dn, "ucsschoolLegalWard", ward_dn)
    _wait_for_v2(guardian_path, "legal_wards", [], auth_header)

    _promote(ward_dn, ou_name, "ucsschoolStudent", "student", ucsschoolLegalGuardian=guardian_dn)

    _wait_for_v2(guardian_path, "legal_wards", [ward_name], auth_header)
