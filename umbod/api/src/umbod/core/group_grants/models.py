from abc import ABC, abstractmethod
from enum import Enum
from typing import Annotated, Generic, TypeVar

from pydantic import (
    ConfigDict,
    JsonValue,
    StringConstraints,
    TypeAdapter,
    field_validator,
)

from umbod.core.groups.models import GroupInstanceId
from umbod.proxies import Model


GrantName = Annotated[
    str,
    StringConstraints(
        strict=True, max_length=64, pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$"
    ),
]
_GRANT_NAME = TypeAdapter(GrantName)


def validate_grant_name(value: object) -> GrantName:
    return _GRANT_NAME.validate_python(value)


class GrantResource(Model, ABC):
    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        validate_default=True,
        revalidate_instances="always",
    )

    kind: GrantName

    @field_validator("kind")
    @classmethod
    def validate_kind(cls, kind: GrantName) -> GrantName:
        return validate_grant_name(kind)

    @abstractmethod
    def canonical_identity_fields(self) -> dict[str, JsonValue]: ...


ResourceT = TypeVar("ResourceT", bound=GrantResource)
ActionT = TypeVar("ActionT", bound=str)


class GroupGrant(Model, Generic[ResourceT, ActionT]):
    model_config = ConfigDict(
        strict=True, frozen=True, extra="forbid", revalidate_instances="always"
    )

    group_instance_id: GroupInstanceId
    resource: ResourceT
    action: ActionT

    @field_validator("action")
    @classmethod
    def validate_action(cls, action: ActionT) -> ActionT:
        validate_grant_name(action)
        return action


class GrantAddition(Enum):
    STORED = "stored"
    GROUP_NOT_FOUND = "group_not_found"
