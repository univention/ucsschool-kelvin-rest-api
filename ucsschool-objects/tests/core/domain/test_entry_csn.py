# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import pytest
from ucsschool_objects import InvalidEntryCSN
from ucsschool_objects.core.domain.entry_csn import tombstone_csn, validate_entry_csn

CSN = "20261220114102.043074Z#000000#000#000000"
NEXT_MICROSECOND = "20261220114102.043075Z#000000#000#000000"
NEXT_COUNTER = "20261220114102.043074Z#000001#000#000000"


def test_validate_entry_csn_returns_a_valid_value() -> None:
    assert validate_entry_csn(CSN) == CSN


@pytest.mark.parametrize(
    "value",
    [
        "",
        "20261220114102Z#000000#000#000000",
        CSN + "~",
        CSN.replace("Z#", "z#"),
        " " + CSN,
        "20261220114102.043074Z#000000#000#00000g",
    ],
)
def test_validate_entry_csn_rejects_other_values(value: str) -> None:
    with pytest.raises(InvalidEntryCSN) as exc_info:
        validate_entry_csn(value)

    assert exc_info.value.value == value


def test_tombstone_csn_sorts_between_the_last_write_and_any_later_one() -> None:
    tombstone = tombstone_csn(CSN)

    assert CSN < tombstone < NEXT_COUNTER < NEXT_MICROSECOND


def test_tombstone_csn_rejects_an_invalid_value() -> None:
    with pytest.raises(InvalidEntryCSN):
        tombstone_csn("not-a-csn")
