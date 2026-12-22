# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

"""add object_version and pending_group_member, cascade school deletes to groups

``object_version`` has one row per LDAP object with the highest ``entryCSN`` seen for it,
whether it is deleted, and the newest ``entryCSN`` delivered by an event,
which deletes are compared with. Every writer claims the version before it writes the
object's state, so the Kelvin DB never goes back to an older state.

``entry_csn`` uses the "C" collation: CSNs are compared as strings, and
only a byte-wise collation orders them by time.

The table starts empty, and the objects already in the Kelvin DB need no
resync: a claim for an object without a version stores one, so each object
gets its version with its first change after the upgrade.

``pending_group_member`` holds group members that have no membership in the
group's school yet, by DN. Group events alone set a group's members; a member
listed before its user has the membership waits here and is linked when the
user gets it. The table starts empty: existing links stay, and a group's next
event records its waiting members.

``group.school_id`` cascades deletes: a school's OU is deleted together with
its groups in LDAP, but a group can outlive it in the Kelvin DB when its delete
event never arrives. Then the school's delete event failed on every delivery
and blocked the queue.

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

_GROUP_SCHOOL_FOREIGN_KEY = "group_school_id_fkey"


def _replace_group_school_foreign_key(ondelete: str) -> None:
    # The constraint was created without a name; look it up instead of
    # relying on PostgreSQL's naming scheme.
    for foreign_key in sa.inspect(op.get_bind()).get_foreign_keys("group"):
        name = foreign_key["name"]
        if foreign_key["referred_table"] == "school" and name:
            op.drop_constraint(name, "group", type_="foreignkey")
    op.create_foreign_key(
        _GROUP_SCHOOL_FOREIGN_KEY, "group", "school", ["school_id"], ["id"], ondelete=ondelete
    )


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
    _ = op.create_table(
        "pending_group_member",
        sa.Column("group_public_id", sa.UUID(), nullable=False),
        sa.Column("member_dn", sa.String(length=4096), nullable=False),
        sa.ForeignKeyConstraint(["group_public_id"], ["group.public_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("group_public_id", "member_dn"),
    )
    op.create_index(
        op.f("ix_pending_group_member_member_dn"), "pending_group_member", ["member_dn"], unique=False
    )
    _replace_group_school_foreign_key("CASCADE")


def downgrade() -> None:
    """Downgrade schema."""
    _replace_group_school_foreign_key("NO ACTION")
    op.drop_index(op.f("ix_pending_group_member_member_dn"), table_name="pending_group_member")
    op.drop_table("pending_group_member")
    op.drop_table("object_version")
