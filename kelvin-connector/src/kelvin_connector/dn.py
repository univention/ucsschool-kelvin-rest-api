# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from typing import cast

import ldap
import ldap.dn


def rdns(dn: str) -> list[tuple[str, str]]:
    """The (attribute, value) of each RDN, leaf first (the first one of a multi-valued RDN).

    Raises `ValueError` for a malformed DN.
    """
    try:
        parsed = cast(
            "list[list[tuple[str, str, int]]]",
            ldap.dn.str2dn(dn),
        )
    except ldap.DECODING_ERROR:  # ty: ignore[missing-attribute]
        raise ValueError(f"Malformed DN syntax: {dn!r}") from None
    return [(rdn[0][0], rdn[0][1]) for rdn in parsed]
