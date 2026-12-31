from typing import Annotated, cast

from pydantic import ConfigDict, StringConstraints

from umbod.core.identity import UuidHex
from umbod.core.persistence import (
    AllOf,
    Equals,
    Field,
    Fields,
    KeyCodec,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
)
from umbod.proxies import Model

from .models import GrantName, GrantTarget


MAX_RESOURCE_KEY_LENGTH = 2048


class GrantKey(Model):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    target_kind: GrantName
    target_id: UuidHex
    resource_kind: GrantName
    resource_key: Annotated[str, StringConstraints(max_length=MAX_RESOURCE_KEY_LENGTH)]
    action: GrantName

    def target(self) -> GrantTarget:
        return GrantTarget(kind=self.target_kind, target_id=self.target_id)


class GrantRow(GrantKey):
    resource_scope: str

    def key(self) -> GrantKey:
        return GrantKey.model_validate(self.model_dump(exclude={"resource_scope"}))


class GrantTargetId(Model):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    target_id: UuidHex


def matches_target(target: GrantTarget) -> AllOf[GrantRow]:
    return AllOf(
        (
            Equals(GRANT_TARGET_KIND, target.kind),
            Equals(GRANT_TARGET_ID, target.target_id),
        )
    )


_IDENTITY = TableIdentity("explicit_grants")
GRANT_TARGET_KIND = Field[GrantRow, str](_IDENTITY, "target_kind", TextCodec())
GRANT_TARGET_ID = Field[GrantRow, str](_IDENTITY, "target_id", TextCodec())
GRANT_RESOURCE_KIND = Field[GrantRow, str](_IDENTITY, "resource_kind", TextCodec())
GRANT_RESOURCE_KEY = Field[GrantRow, str](_IDENTITY, "resource_key", TextCodec())
GRANT_ACTION = Field[GrantRow, str](_IDENTITY, "action", TextCodec())
GRANT_RESOURCE_SCOPE = Field[GrantRow, str](_IDENTITY, "resource_scope", TextCodec())
_KEY_FIELDS = cast(
    tuple[Field[GrantRow, object], ...],
    (
        GRANT_TARGET_KIND,
        GRANT_TARGET_ID,
        GRANT_RESOURCE_KIND,
        GRANT_RESOURCE_KEY,
        GRANT_ACTION,
    ),
)
GRANT_TABLE = Table(
    _IDENTITY,
    RowCodec(GrantRow, (*_KEY_FIELDS, cast(Field[GrantRow, object], GRANT_RESOURCE_SCOPE))),
    KeyCodec(GrantKey, _KEY_FIELDS),
)
GRANT_TARGET_PROJECTION = Fields(
    GrantTargetId, (cast(Field[GrantRow, object], GRANT_TARGET_ID),)
)
