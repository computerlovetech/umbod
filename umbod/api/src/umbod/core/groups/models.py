from dataclasses import dataclass, field
from typing import Annotated, ClassVar, Literal

from pydantic import (
    ConfigDict,
    Field,
    AfterValidator,
    field_validator,
)

from umbod.core.identity import UuidHex
from umbod.core.tool_exposure import Exposure
from umbod.proxies import Model


def require_nonblank_label(value: str) -> str:
    if not value.strip():
        raise ValueError("Group label must not be blank")
    return value.strip()


GroupLabel = Annotated[
    str, Field(max_length=200), AfterValidator(require_nonblank_label)
]
GroupDescription = Annotated[str, Field(max_length=2000)]
GroupRevision = Annotated[int, Field(strict=True, gt=0)]
GroupInstanceId = UuidHex


class GroupIdentifier(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    group_id: str


class GroupInstance(GroupIdentifier):
    instance_id: GroupInstanceId


class Group(GroupIdentifier):
    label: str
    description: GroupDescription
    revision: GroupRevision


class GroupCatalogueEntry(Group):
    instance_id: GroupInstanceId

    def to_group(self) -> Group:
        return Group(
            group_id=self.group_id,
            label=self.label,
            description=self.description,
            revision=self.revision,
        )


class RegisterGroup(GroupIdentifier):
    @field_validator("group_id")
    @classmethod
    def require_nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Group ID must not be empty")
        return value


class RegisterGroupMetadata(RegisterGroup):
    label: GroupLabel
    description: GroupDescription


class UpdateGroupMetadata(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    label: GroupLabel
    description: GroupDescription
    expected_revision: GroupRevision


type GroupDeletionCode = Literal[
    "group_not_found", "group_revision_conflict", "group_in_use", "group_mapped", "group_deletion_check_unavailable",
]


@dataclass(frozen=True, slots=True)
class GroupInUse:
    code: ClassVar[GroupDeletionCode] = "group_in_use"
    message: ClassVar[str] = "Remove group permissions and ownership before deleting this group."


@dataclass(frozen=True, slots=True)
class GroupNotFound:
    code: ClassVar[GroupDeletionCode] = "group_not_found"


@dataclass(frozen=True, slots=True)
class GroupRevisionConflict:
    code: ClassVar[GroupDeletionCode] = "group_revision_conflict"


@dataclass(frozen=True, slots=True)
class GroupAlreadyExists:
    pass


@dataclass(frozen=True, slots=True)
class GroupMapped:
    code: ClassVar[GroupDeletionCode] = "group_mapped"
    message: ClassVar[str] = "Remove this group from the live provider group overrides before deleting it."


@dataclass(frozen=True, slots=True)
class GroupDeletionCheckUnavailable:
    code: ClassVar[GroupDeletionCode] = "group_deletion_check_unavailable"
    message: ClassVar[str] = "Could not check the provider group overrides."


@dataclass(frozen=True, slots=True)
class GroupDeletionAllowed:
    pass


@dataclass(frozen=True, slots=True)
class GroupDeleted:
    pass


@dataclass(frozen=True, slots=True)
class PreparedGroupDeletion:
    group: Group
    instance_id: GroupInstanceId = field(repr=False)
    exposure_overrides: tuple[tuple[str, Exposure], ...] = field(default=(), repr=False)


GroupDeletionPolicyRejection = GroupMapped | GroupDeletionCheckUnavailable
GroupDeletionRejection = GroupNotFound | GroupRevisionConflict | GroupInUse | GroupDeletionPolicyRejection
