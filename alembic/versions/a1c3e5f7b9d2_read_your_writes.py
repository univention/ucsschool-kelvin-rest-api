# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""add object_version

One row per LDAP object with the highest ``entryCSN`` seen for it,
whether it is deleted, and the newest ``entryCSN`` delivered by an event,
which deletes are compared with. Every writer claims the version before it writes the
object's state, so the Kelvin DB never goes back to an older state.

``entry_csn`` uses the "C" collation: CSNs are compared as strings, and
only a byte-wise collation orders them by time.

The table starts empty, and the objects already in the Kelvin DB need no
resync: a claim for an object without a version stores one, so each object
gets its version with its first change after the upgrade.

Revision ID: a1c3e5f7b9d2
Revises: e3d39f016714
Create Date: 2026-12-21 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1c3e5f7b9d2"
down_revision: str | Sequence[str] | None = "e3d39f016714"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    _ = op.create_table(
        "object_version",
        sa.Column("public_id", sa.UUID(), nullable=False),
        sa.Column("entry_csn", sa.String(length=64, collation="C"), nullable=False),
        sa.Column("deleted", sa.BOOLEAN(), nullable=False),
        sa.Column("event_csn", sa.String(length=64, collation="C"), nullable=True),
        sa.PrimaryKeyConstraint("public_id"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("object_version")
