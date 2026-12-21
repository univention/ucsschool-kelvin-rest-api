# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""Unit tests for the pure ``_user_to_model`` helpers in the v2 user router.

These exercise the group-classification logic in isolation, building real
domain objects (``User``/``Group``/``Role``/``School``) instead of talking to a
live backend. The full ``_user_to_model`` path (URL building, model assembly)
remains covered by the integration tests in ``test_route_user.py``.
"""

import uuid
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from ucsschool_objects import UNLOADED, Group, Role, School, SchoolMembership, User

from ucsschool.kelvin.routers.v1.user import UserCreateModel, UserPatchModel
from ucsschool.kelvin.routers.v2 import user as user_router
from ucsschool.kelvin.routers.v2.user import _school_classes_and_workgroups


def _group(name: str, school: str, *roles: str) -> Group:
    """Build a ``Group`` carrying only the fields the helper reads.

    The helper touches ``group.name``, ``group.school.name`` and
    ``group.roles[].name``; everything else is left ``UNLOADED``.
    """
    return Group(
        public_id=uuid.uuid4(),
        name=name,
        school=School(public_id=uuid.uuid4(), name=school),
        roles={Role(public_id=uuid.uuid4(), name=role) for role in roles},
    )


def _user(*groups: Group) -> User:
    # ``user.groups`` aggregates the groups of every school membership and
    # returns a set, so the per-school lists are built in arbitrary order; one
    # membership holding all groups is enough to exercise the helper (and guards
    # the "sort for deterministic output" behaviour).
    school_id = uuid.uuid4()
    membership = SchoolMembership(
        school=School(public_id=school_id, name="DEMOSCHOOL"),
        is_primary=True,
        roles=set(),
        groups=set(groups),
    )
    return User(
        public_id=uuid.uuid4(),
        record_uid=UNLOADED,
        source_uid=UNLOADED,
        name=UNLOADED,
        firstname=UNLOADED,
        lastname=UNLOADED,
        active=UNLOADED,
        school_memberships={school_id: membership},
        legal_wards=UNLOADED,
        legal_guardians=UNLOADED,
    )


async def test_a_user_without_its_primary_school_is_not_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listed, left = _user(), _user()
    left.name = "left"
    for membership in left.school_memberships.values():
        membership.is_primary = False
    mapper = SimpleNamespace(public_ids_to_dns=AsyncMock(return_value={}))
    monkeypatch.setattr(user_router, "sqlalchemy_mapper_factory", lambda session: mapper)
    to_model = AsyncMock(side_effect=lambda user, *args, **kwargs: user.public_id)
    monkeypatch.setattr(user_router, "_user_to_model", to_model)

    logger = MagicMock()
    monkeypatch.setattr(user_router, "logger", logger)

    models = await user_router._users_to_models([left, listed], cast(Any, None), cast(Any, None))
    await user_router._users_to_models([left], cast(Any, None), cast(Any, None))

    assert models == [listed.public_id]
    logger.warning.assert_called_once()


def test_no_groups_yields_empty_dicts() -> None:
    school_classes, workgroups = _school_classes_and_workgroups(_user())
    assert school_classes == {}
    assert workgroups == {}


def test_school_class_and_workgroup_are_split_by_role() -> None:
    user = _user(
        _group("DEMOSCHOOL-1a", "DEMOSCHOOL", "school_class"),
        _group("DEMOSCHOOL-chess", "DEMOSCHOOL", "workgroup"),
    )
    school_classes, workgroups = _school_classes_and_workgroups(user)
    assert school_classes == {"DEMOSCHOOL": ["1a"]}
    assert workgroups == {"DEMOSCHOOL": ["chess"]}


def test_relative_name_strips_only_the_school_prefix_with_multiple_hyphens() -> None:
    # Regression guard against the old ``split("-")[1]`` which mangled relative
    # names that themselves contain hyphens.
    user = _user(
        _group("DEMOSCHOOL-7-grade-a", "DEMOSCHOOL", "school_class"),
        _group("DEMOSCHOOL-robotics-club-2024", "DEMOSCHOOL", "workgroup"),
    )
    school_classes, workgroups = _school_classes_and_workgroups(user)
    assert school_classes == {"DEMOSCHOOL": ["7-grade-a"]}
    assert workgroups == {"DEMOSCHOOL": ["robotics-club-2024"]}


def test_relative_name_when_school_name_contains_a_hyphen() -> None:
    user = _user(_group("my-school-1a", "my-school", "school_class"))
    school_classes, _ = _school_classes_and_workgroups(user)
    assert school_classes == {"my-school": ["1a"]}


def test_relative_name_strips_prefix_only_not_recurring_substring() -> None:
    # The school-name fragment may reappear inside the relative name; only the
    # leading prefix must be stripped (guards against a global .replace()).
    user = _user(_group("a-a-1", "a", "school_class"))
    school_classes, _ = _school_classes_and_workgroups(user)
    assert school_classes == {"a": ["a-1"]}


def test_groups_are_grouped_per_school() -> None:
    user = _user(
        _group("SCHOOL1-1a", "SCHOOL1", "school_class"),
        _group("SCHOOL2-2b", "SCHOOL2", "school_class"),
    )
    school_classes, workgroups = _school_classes_and_workgroups(user)
    assert school_classes == {"SCHOOL1": ["1a"], "SCHOOL2": ["2b"]}
    assert workgroups == {}


def test_per_school_lists_are_sorted_deterministically() -> None:
    user = _user(
        _group("DEMOSCHOOL-3c", "DEMOSCHOOL", "school_class"),
        _group("DEMOSCHOOL-1a", "DEMOSCHOOL", "school_class"),
        _group("DEMOSCHOOL-2b", "DEMOSCHOOL", "school_class"),
    )
    school_classes, _ = _school_classes_and_workgroups(user)
    assert school_classes == {"DEMOSCHOOL": ["1a", "2b", "3c"]}


def test_schools_without_class_or_workgroup_are_not_pre_seeded() -> None:
    # A group with neither role must not create an (empty) entry, matching v1.
    user = _user(
        _group("DEMOSCHOOL-domain-users", "DEMOSCHOOL", "some_other_role"),
        _group("DEMOSCHOOL-1a", "DEMOSCHOOL", "school_class"),
    )
    school_classes, workgroups = _school_classes_and_workgroups(user)
    assert school_classes == {"DEMOSCHOOL": ["1a"]}
    assert workgroups == {}


def test_group_with_both_roles_lands_in_both_mappings() -> None:
    user = _user(_group("DEMOSCHOOL-hybrid", "DEMOSCHOOL", "school_class", "workgroup"))
    school_classes, workgroups = _school_classes_and_workgroups(user)
    assert school_classes == {"DEMOSCHOOL": ["hybrid"]}
    assert workgroups == {"DEMOSCHOOL": ["hybrid"]}


def test_a_number_is_accepted_for_a_string_field() -> None:
    assert UserPatchModel.model_validate({"record_uid": 123}).record_uid == "123"


@pytest.mark.parametrize(
    "field, value",
    [("birthday", 20200101), ("expiration_date", True), ("ucsschool_roles", None), ("school", None)],
)
def test_a_wrongly_typed_value_is_a_validation_error(field: str, value: object) -> None:
    """pydantic 2 lets a TypeError from a validator escape as a 500; pydantic 1 answered 422."""
    data = {
        "name": "a",
        "firstname": "A",
        "lastname": "B",
        "schools": ["https://h.test/schools/S"],
        "roles": [],
    }
    with pytest.raises(ValidationError):
        _ = UserCreateModel.model_validate({**data, field: value})
