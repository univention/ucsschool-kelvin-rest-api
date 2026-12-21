# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""LDAP ``entryCSN`` values as versions of the objects in the Kelvin DB.

An ``entryCSN`` such as ``20261220114102.043074Z#000000#000#000000`` has a
fixed length, so comparing two of them as byte strings orders them by
time, then by the counter, the server ID and the modification number.
"""

from __future__ import annotations

import re

from ucsschool_objects.core.domain.errors import InvalidEntryCSN

_ENTRY_CSN = re.compile(r"\d{14}\.\d{6}Z#[0-9a-f]{6}#[0-9a-f]{3}#[0-9a-f]{6}")

# Sorts after every character of an entryCSN, so last_csn + TOMBSTONE_SUFFIX
# is greater than last_csn and smaller than any later entryCSN.
TOMBSTONE_SUFFIX = "~"


# Sorts before every real entryCSN: the version of an object that a writer saw
# deleted before it knew any version of it.
UNKNOWN_ENTRY_CSN = "00000000000000.000000Z#000000#000#000000"


def validate_entry_csn(value: str) -> str:
    if _ENTRY_CSN.fullmatch(value) is None:
        raise InvalidEntryCSN(value)
    return value


def tombstone_csn(last_entry_csn: str) -> str:
    """Version of a deletion, derived from the object's last ``entryCSN``.

    LDAP assigns no ``entryCSN`` to a deletion; delete events only carry the
    one of the last write before it.
    """
    return validate_entry_csn(last_entry_csn) + TOMBSTONE_SUFFIX
