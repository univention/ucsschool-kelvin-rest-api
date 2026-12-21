# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

from datetime import date
from typing import Annotated, Iterable

from loguru import logger
from pydantic import (
    UUID1,
    UUID4,
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
)
from ucsschool_objects import InvalidEntryCSN, validate_entry_csn

# ── Per-type properties models ────────────────────────────────────────────────

# univention object identifier type
UOID = UUID1 | UUID4


def _validate_entry_csn(value: str) -> str:
    try:
        return validate_entry_csn(value)
    except InvalidEntryCSN as exc:
        raise ValueError(str(exc)) from exc


# Checked here, not first by the version guard: an event that fails validation
# is dropped at once instead of failing on each of its deliveries.
EntryCSN = Annotated[str, AfterValidator(_validate_entry_csn)]


class UcsschoolRole(BaseModel):
    role: str
    context: str
    school: str


class GuardianRole(BaseModel):
    app: str
    namespace: str
    role_name: str


def _parse_ucsschool_role_item(v: str | UcsschoolRole) -> dict[str, str] | UcsschoolRole:
    """Split like ucs-school-lib's get_role_info"""
    if isinstance(v, str):
        role, context, school = v.split(":")
        return {"role": role, "context": context, "school": school}
    return v


def _parse_ucsschool_roles(
    values: Iterable[str | UcsschoolRole],
) -> list[dict[str, str] | UcsschoolRole]:
    """Skip malformed role strings instead of rejecting the whole object

    one garbage entry must not make an otherwise valid user or group invisible
    to the cache. An object with no parseable role at all still fails
    validation through min_length.
    """
    roles = []
    for item in values:
        try:
            roles.append(_parse_ucsschool_role_item(item))
        except ValueError:
            logger.warning("Ignoring malformed ucsschool role string {!r}", item)
    return roles


def _parse_guardian_role_item(v: str | GuardianRole) -> dict[str, str] | GuardianRole:
    if isinstance(v, str):
        app, namespace, role_name = v.split(":")
        return {"app": app, "namespace": namespace, "role_name": role_name}
    return v


class UserProperties(BaseModel):
    univentionObjectIdentifier: UOID
    entryCSN: EntryCSN
    ucsschoolRole: list[UcsschoolRole] = Field(..., min_length=1)
    username: str
    school: list[str]
    groups: list[str]
    ucsschoolLegalWard: list[str] = Field(default_factory=list)
    ucsschoolLegalGuardian: list[str] = Field(default_factory=list)
    disabled: bool
    firstname: str
    lastname: str
    ucsschoolRecordUID: str | None = None
    ucsschoolSourceUID: str | None = None
    mailPrimaryAddress: str | None = None
    birthday: date | None = None
    userexpiry: date | None = None

    @field_validator("ucsschoolRole", mode="before")
    @classmethod
    def parse_ucsschool_roles(
        cls, v: Iterable[str | UcsschoolRole]
    ) -> list[dict[str, str] | UcsschoolRole]:
        return _parse_ucsschool_roles(v)

    model_config = ConfigDict(extra="allow")


class GroupProperties(BaseModel):
    univentionObjectIdentifier: UOID
    entryCSN: EntryCSN
    ucsschoolRole: list[UcsschoolRole] = Field(..., min_length=1)
    name: str
    allowedEmailUsers: list[str]
    allowedEmailGroups: list[str]
    users: list[str]
    mailAddress: str | None = None
    description: str | None = None
    guardianMemberRoles: list[Annotated[GuardianRole, BeforeValidator(_parse_guardian_role_item)]]

    @field_validator("ucsschoolRole", mode="before")
    @classmethod
    def parse_ucsschool_roles(
        cls, v: Iterable[str | UcsschoolRole]
    ) -> list[dict[str, str] | UcsschoolRole]:
        return _parse_ucsschool_roles(v)

    model_config = ConfigDict(extra="allow")


class SchoolProperties(BaseModel):
    univentionObjectIdentifier: UOID
    entryCSN: EntryCSN
    name: str
    displayName: str
    ucsschoolClassShareFileServer: str | None = None
    ucsschoolHomeShareFileServer: str | None = None
    model_config = ConfigDict(extra="allow")


# ── Payload models (dn + typed properties) ───────────────────────────────────


class EventPayload(BaseModel):
    dn: str = Field(..., min_length=1)
    id: str
    position: str
    object_type: str = Field(..., alias="objectType")
    model_config = ConfigDict(extra="allow")


class UserPayload(EventPayload):
    properties: UserProperties


class GroupPayload(EventPayload):
    properties: GroupProperties


class SchoolPayload(EventPayload):
    properties: SchoolProperties


class DeletedObjectProperties(BaseModel):
    """Properties of a deleted object — only the identifier and its version are required.

    The rest of a deleted object's state may be malformed (it may even be the
    reason it was deleted) and must not prevent removing it from the cache:
    a dropped delete event leaves a stale row that no future event can ever
    repair.
    """

    univentionObjectIdentifier: UOID
    entryCSN: EntryCSN
    username: str = ""
    name: str = ""
    model_config = ConfigDict(extra="allow")


class DeletePayload(EventPayload):
    properties: DeletedObjectProperties


# ── Per-operation event models ────────────────────────────────────────────────


class EventBase(BaseModel):
    timestamp: str
    sequence_number: int


class UserCreateEvent(EventBase):
    new: UserPayload


class UserModifyEvent(EventBase):
    new: UserPayload


class UserDeleteEvent(EventBase):
    old: DeletePayload


class UserDemoteEvent(EventBase):
    """A user that lost its school role, which removes it from the Kelvin DB.

    Unlike a deletion, it leaves no tombstone: the object still exists in
    LDAP and comes back with its next event that carries a school role.
    """

    new: DeletePayload


class GroupCreateEvent(EventBase):
    new: GroupPayload


class GroupModifyEvent(EventBase):
    new: GroupPayload


class GroupDeleteEvent(EventBase):
    old: DeletePayload


class GroupDemoteEvent(EventBase):
    """A group that lost its school role; see UserDemoteEvent."""

    new: DeletePayload


class SchoolCreateEvent(EventBase):
    new: SchoolPayload


class SchoolModifyEvent(EventBase):
    new: SchoolPayload


class SchoolDeleteEvent(EventBase):
    old: DeletePayload


class HostGroupProperties(BaseModel):
    univentionObjectIdentifier: UOID
    entryCSN: EntryCSN
    description: str | None = None
    name: str
    hosts: list[str]
    model_config = ConfigDict(extra="allow")


class HostGroupPayload(EventPayload):
    properties: HostGroupProperties


class HostGroupCreateEvent(EventBase):
    new: HostGroupPayload


class HostGroupModifyEvent(EventBase):
    new: HostGroupPayload


class HostGroupDeleteEvent(EventBase):
    old: HostGroupPayload
