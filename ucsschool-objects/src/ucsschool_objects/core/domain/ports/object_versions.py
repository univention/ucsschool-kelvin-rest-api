# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""Port for the version guard of the objects in the Kelvin DB.

Every writer claims the object's version before it writes the object's
state, in the same transaction, and writes nothing if the claim fails.
Then the Kelvin DB ends at the newest state of an object, whatever the order
in which the Provisioning queue and Kelvin's own writes arrive.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from uuid import UUID


@dataclass(frozen=True)
class ObjectVersion:
    public_id: UUID
    entry_csn: str
    deleted: bool
    event_csn: str | None = None


class ObjectVersions(Protocol):
    async def claim(
        self, public_id: UUID, entry_csn: str, *, create: bool = False, direct: bool = False
    ) -> bool:  # pragma: no cover
        """Record ``entry_csn`` as the object's version if it is newer than the stored one.

        Returns whether the caller may write the object's state. The claim
        locks the version until the transaction ends, so concurrent writers
        of the same object are serialised.

        Only a create (``create=True``) may revive a deleted object, e.g. one
        restored from the UDM recycle bin, which keeps its identifier but
        gets a newer ``entryCSN``.

        A claim from an event also records ``entry_csn`` as the newest
        version the queue delivered, even if it is not newer than the stored
        one. A direct claim (``direct=True``), for a state read back from UDM
        after a write through the Kelvin API, doesn't.
        """

        ...

    async def tombstone(self, public_id: UUID, last_entry_csn: str) -> bool:  # pragma: no cover
        """Mark the object deleted, versioned just after its last ``entryCSN``.

        Applies unless the queue has delivered a version at or after the
        deletion: a delete event carries the last state the listener knew,
        which can be older than a state stored by a direct claim.
        Also records a tombstone for an object without a version yet, so
        that a late write for it is dropped. Returns whether the caller may
        delete the object's state.
        """

        ...

    async def mark_deleted(self, public_id: UUID) -> None:  # pragma: no cover
        """Mark the object deleted while its deletion's version is unknown yet.

        For writers that learn about a deletion without a delete event, e.g.
        when the object has vanished from UDM. Keeps the stored version, so
        the delete event still applies its tombstone, and blocks every later
        write except a create. An object without a version, such as one
        stored before the version guard existed, gets one that is older than
        every ``entryCSN``, so its queued modify events can't bring it back.
        """

        ...

    async def get(self, public_id: UUID) -> ObjectVersion | None:  # pragma: no cover
        """Return the stored version of the object, or ``None``."""

        ...
