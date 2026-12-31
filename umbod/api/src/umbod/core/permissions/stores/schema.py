from umbod.core.group_grants.models import GrantName
from umbod.core.identity import UuidHex
from umbod.core.groups.stores.schema import (
    GROUP_ID as GROUP_ID,
    GROUP_IDENTITY as GROUP_IDENTITY,
    GROUP_ID_PROJECTION as GROUP_ID_PROJECTION,
    GROUP_TABLE as GROUP_TABLE,
    GroupIdResult as GroupIdResult,
    PermissionGroupKey as PermissionGroupKey,
    PermissionGroupRecord as PermissionGroupRecord,
)
from typing import cast

from pydantic import ConfigDict, Field as ModelField

from umbod.proxies import Model
from umbod.core.persistence.query import (
    Field,
    Fields,
    IntegerCodec,
    KeyCodec,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
)


class GroupConnectorPermissionRecord(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    connector_id: str


class GroupConnectorPermissionKey(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    connector_id: str


class CapabilityRecipient(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    target_kind: GrantName
    target_id: str


class CapabilityPermissionKey(CapabilityRecipient):
    connector_id: str
    capability_kind: str
    capability_key: str


class CapabilityPermissionRecord(CapabilityPermissionKey):
    grant_id: UuidHex


class CapabilityRevisionRecord(CapabilityRecipient):
    revision: int = ModelField(gt=0)


class ConnectorIdResult(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector_id: str


class ConnectorCapabilityResult(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector_id: str
    capability_kind: str
    capability_key: str


CONNECTOR_PERMISSION_IDENTITY = TableIdentity("mcp_group_connector_permissions")
CONNECTOR_PERMISSION_GROUP_ID = Field[GroupConnectorPermissionRecord, str](
    CONNECTOR_PERMISSION_IDENTITY, "group_id", TextCodec()
)
CONNECTOR_PERMISSION_CONNECTOR_ID = Field[GroupConnectorPermissionRecord, str](
    CONNECTOR_PERMISSION_IDENTITY, "connector_id", TextCodec()
)
_CONNECTOR_PERMISSION_FIELDS = cast(
    tuple[Field[GroupConnectorPermissionRecord, object], ...],
    (CONNECTOR_PERMISSION_GROUP_ID, CONNECTOR_PERMISSION_CONNECTOR_ID),
)
CONNECTOR_PERMISSION_TABLE = Table(
    CONNECTOR_PERMISSION_IDENTITY,
    RowCodec(GroupConnectorPermissionRecord, _CONNECTOR_PERMISSION_FIELDS),
    KeyCodec(GroupConnectorPermissionKey, _CONNECTOR_PERMISSION_FIELDS),
)
CONNECTOR_PERMISSION_GROUP_ID_PROJECTION = Fields(
    GroupIdResult,
    cast(
        tuple[Field[GroupConnectorPermissionRecord, object], ...], (CONNECTOR_PERMISSION_GROUP_ID,)
    ),
)
CONNECTOR_ID_PROJECTION = Fields(
    ConnectorIdResult,
    cast(
        tuple[Field[GroupConnectorPermissionRecord, object], ...],
        (CONNECTOR_PERMISSION_CONNECTOR_ID,),
    ),
)

CAPABILITY_PERMISSION_IDENTITY = TableIdentity("mcp_capability_grants")
CAPABILITY_PERMISSION_TARGET_KIND = Field[CapabilityPermissionRecord, str](
    CAPABILITY_PERMISSION_IDENTITY, "target_kind", TextCodec()
)
CAPABILITY_PERMISSION_TARGET_ID = Field[CapabilityPermissionRecord, str](
    CAPABILITY_PERMISSION_IDENTITY, "target_id", TextCodec()
)
CAPABILITY_PERMISSION_CONNECTOR_ID = Field[CapabilityPermissionRecord, str](
    CAPABILITY_PERMISSION_IDENTITY, "connector_id", TextCodec()
)
CAPABILITY_PERMISSION_KIND = Field[CapabilityPermissionRecord, str](
    CAPABILITY_PERMISSION_IDENTITY, "capability_kind", TextCodec()
)
CAPABILITY_PERMISSION_KEY = Field[CapabilityPermissionRecord, str](
    CAPABILITY_PERMISSION_IDENTITY, "capability_key", TextCodec()
)
_GRANT_ID = Field[CapabilityPermissionRecord, str](CAPABILITY_PERMISSION_IDENTITY, "grant_id", TextCodec())
_CAPABILITY_PERMISSION_FIELDS = cast(
    tuple[Field[CapabilityPermissionRecord, object], ...],
    (
        CAPABILITY_PERMISSION_TARGET_KIND,
        CAPABILITY_PERMISSION_TARGET_ID,
        CAPABILITY_PERMISSION_CONNECTOR_ID,
        CAPABILITY_PERMISSION_KIND,
        CAPABILITY_PERMISSION_KEY,
    ),
)
CAPABILITY_PERMISSION_TABLE = Table(
    CAPABILITY_PERMISSION_IDENTITY,
    RowCodec(CapabilityPermissionRecord, (*_CAPABILITY_PERMISSION_FIELDS, _GRANT_ID)),
    KeyCodec(CapabilityPermissionKey, _CAPABILITY_PERMISSION_FIELDS),
)
CAPABILITY_RECIPIENT_PROJECTION = Fields(
    CapabilityRecipient,
    _CAPABILITY_PERMISSION_FIELDS[:2],
)
CONNECTOR_CAPABILITY_PROJECTION = Fields(
    ConnectorCapabilityResult,
    cast(
        tuple[Field[CapabilityPermissionRecord, object], ...],
        (
            CAPABILITY_PERMISSION_CONNECTOR_ID,
            CAPABILITY_PERMISSION_KIND,
            CAPABILITY_PERMISSION_KEY,
        ),
    ),
)

CAPABILITY_REVISION_IDENTITY = TableIdentity("mcp_capability_grant_revisions")
CAPABILITY_REVISION_TARGET_KIND = Field[CapabilityRevisionRecord, str](
    CAPABILITY_REVISION_IDENTITY, "target_kind", TextCodec()
)
CAPABILITY_REVISION_TARGET_ID = Field[CapabilityRevisionRecord, str](
    CAPABILITY_REVISION_IDENTITY, "target_id", TextCodec()
)
_REVISION = Field[CapabilityRevisionRecord, int](CAPABILITY_REVISION_IDENTITY, "revision", IntegerCodec())
_REVISION_KEY_FIELDS = cast(
    tuple[Field[CapabilityRevisionRecord, object], ...],
    (CAPABILITY_REVISION_TARGET_KIND, CAPABILITY_REVISION_TARGET_ID),
)
CAPABILITY_REVISION_TABLE = Table(
    CAPABILITY_REVISION_IDENTITY,
    RowCodec(CapabilityRevisionRecord, (*_REVISION_KEY_FIELDS, _REVISION)),
    KeyCodec(CapabilityRecipient, _REVISION_KEY_FIELDS),
)
