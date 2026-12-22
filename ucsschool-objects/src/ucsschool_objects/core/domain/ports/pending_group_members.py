# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""Port for group members that wait for their membership in the group's school.

Group events alone decide a group's members. A member is linked through its
(user, school) membership, which only the user's own events create, so a
group can list a member before it can be linked. The group stores such a
member here, and the user links it once it has the membership.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Collection
    from uuid import UUID


class PendingGroupMembers(Protocol):
    async def replace(
        self, group_public_id: UUID, member_dns: Collection[str]
    ) -> None:  # pragma: no cover
        """Store the group's members that are not linked, replacing the ones stored before."""

        ...

    async def members_waiting_in(self, group_public_id: UUID) -> set[str]:  # pragma: no cover
        """Return the DNs the group lists as members not linked yet."""

        ...

    async def groups_waiting_for(self, member_dn: str) -> set[UUID]:  # pragma: no cover
        """Return the groups that list ``member_dn`` as a member not linked yet."""

        ...

    async def add(self, member_dn: str, group_public_ids: Collection[UUID]) -> None:  # pragma: no cover
        """Store ``member_dn`` as a waiting member of the given groups, keeping their others."""

        ...

    async def remove(
        self, member_dn: str, group_public_ids: Collection[UUID]
    ) -> None:  # pragma: no cover
        """Forget ``member_dn`` as a waiting member of the given groups."""

        ...

    async def lock(self, members: Collection[str]) -> None:  # pragma: no cover
        """Hold the locks of the given members until the transaction ends.

        Waits while another transaction holds one of them. Two members can
        share a lock, which only makes their transactions wait for each other.
        """

        ...
