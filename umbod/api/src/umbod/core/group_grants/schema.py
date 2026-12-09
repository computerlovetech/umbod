from typing import Annotated, cast

from pydantic import ConfigDict, StringConstraints

from umbod.core.groups.models import GroupInstanceId
from umbod.core.persistence import (
    Field,
    Fields,
    KeyCodec,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
)
from umbod.proxies import Model

from .models import GrantName


MAX_RESOURCE_KEY_LENGTH = 2048


class GroupGrantRow(Model):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    group_instance_id: GroupInstanceId
    resource_kind: GrantName
    resource_key: Annotated[str, StringConstraints(max_length=MAX_RESOURCE_KEY_LENGTH)]
    action: GrantName


class GrantGroupInstance(Model):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    group_instance_id: GroupInstanceId


_IDENTITY = TableIdentity("explicit_group_grants")
GRANT_GROUP_INSTANCE_ID = Field[GroupGrantRow, str](
    _IDENTITY, "group_instance_id", TextCodec()
)
GRANT_RESOURCE_KIND = Field[GroupGrantRow, str](_IDENTITY, "resource_kind", TextCodec())
GRANT_RESOURCE_KEY = Field[GroupGrantRow, str](_IDENTITY, "resource_key", TextCodec())
GRANT_ACTION = Field[GroupGrantRow, str](_IDENTITY, "action", TextCodec())
_KEY_FIELDS = cast(
    tuple[Field[GroupGrantRow, object], ...],
    (GRANT_GROUP_INSTANCE_ID, GRANT_RESOURCE_KIND, GRANT_RESOURCE_KEY, GRANT_ACTION),
)
GROUP_GRANT_TABLE = Table(
    _IDENTITY,
    RowCodec(GroupGrantRow, _KEY_FIELDS),
    KeyCodec(GroupGrantRow, _KEY_FIELDS),
)
GRANT_GROUP_INSTANCE_PROJECTION = Fields(
    GrantGroupInstance, (cast(Field[GroupGrantRow, object], GRANT_GROUP_INSTANCE_ID),)
)
