# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""
Regression test for the "<:umlauts>" command of pattern_replace.
Expected values were captured with unidecode 1.4.0 before the swap to text-unidecode,
except the rows below the marker, which pin where text-unidecode differs.
"""

import pytest

from univention.admin import pattern_replace

NAMES: list[tuple[str, str]] = [
    ("Müller-Lüdenscheidt", "Mueller-Luedenscheidt"),
    ("Łukasz Żółć", "Lukasz Zolc"),
    ("Đorđe Ćirić", "Dorde Ciric"),
    ("Ştefan Ţurcanu", "Stefan Turcanu"),
    ("Øystein Ærø", "Oystein AEro"),
    ("Åsa Ångström", "Asa Angstroem"),
    ("Çağrı Şahin", "Cagri Sahin"),
    ("Nguyễn Văn Đức", "Nguyen Van Duc"),
    ("José Ñúñez", "Jose Nunez"),
    ("François Lefèvre", "Francois Lefevre"),
    ("Strauß", "Strauss"),
    ("Ольга Щукина", "Ol'ga Shchukina"),
    # text-unidecode differs from unidecode 1.4.0 from here on
    ("Ɂa Ꞌb", "a b"),
    ("STRAUẞ", "STRAUSs"),
]


@pytest.mark.parametrize(("name", "expected"), NAMES)
def test_umlauts_command_transliterates_name(name: str, expected: str) -> None:
    # Same call as ImportUser.normalize()/ImportUser.username_scheme():
    # the umlauts command runs globally after the attribute substitution.
    assert pattern_replace(f"<:umlauts>{name}", {}) == expected
