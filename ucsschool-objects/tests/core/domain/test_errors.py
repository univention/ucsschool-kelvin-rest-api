# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from ucsschool_objects import EntityNotFound, ReferenceNotFound


def test_entity_not_found_message() -> None:
    assert str(EntityNotFound("User", "a")) == "User with public_id='a' was not found."


def test_reference_not_found_message_names_the_reference() -> None:
    assert str(ReferenceNotFound("User", "a")) == "Referenced User with public_id='a' does not exist."


def test_reference_not_found_message_names_every_reference() -> None:
    error = ReferenceNotFound("User", "a", "b")
    assert (error.public_id, error.public_ids) == ("a", ("a", "b"))
    assert str(error) == "Referenced User objects with public_ids=['a', 'b'] do not exist."
