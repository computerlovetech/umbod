from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator, BeforeValidator, ConfigDict, Field, StrictBool, StringConstraints,
    field_validator, model_validator,
)

from umbod.core.administrator.grants.assignments import GroupGrantAssignment
from umbod.core.administrator.grants.target_groups import GroupNamespaceRow
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.filesystem.group_grants import FilesystemGrantAction, FilesystemNodeResource
from umbod.core.filesystem.target_grants import (
    FilesystemGrantSnapshot,
    NamespaceAccessRow,
    NamespaceAssignment,
)
from umbod.core.group_grants.models import GrantName, GrantTarget
from umbod.core.groups.models import GroupInstance
from umbod.core.permissions import ConnectorCapabilityRef
from umbod.core.permissions.authority import ConnectorGrantSnapshot
from umbod.core.permissions.target_exposure import TargetExposureSnapshot
from umbod.core.skills.grant_catalogue import PublishedSkillMetadata, SkillGrantCatalogueItem
from umbod.core.skills.grants import SkillRef
from umbod.core.skills.target_grants import SkillGrantSnapshot
from umbod.core.system_settings.group_exposure import GroupConnectorOverride, GroupProviderView
from umbod.core.system_settings.models import ConnectorProviderKey
from umbod.core.tool_exposure import ExposureMode
from umbod.proxies import Model


Revision = Annotated[int, Field(strict=True, ge=0)]
Etag = Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9a-f]{64}$")]
Nonblank = Annotated[str, StringConstraints(strict=True, pattern=r"\S")]


def _distinct[T](refs: tuple[T, ...]) -> tuple[T, ...]:
    if len(set(refs)) != len(refs):
        raise ValueError("Duplicate reference")
    return refs


def _memberships[T: GroupInstance](groups: tuple[T, ...]) -> tuple[T, ...]:
    _distinct(tuple(group.group_id for group in groups))
    _distinct(tuple(group.instance_id for group in groups))
    return groups


class GrantModel(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class PermissionDomainView(GrantModel):
    domain: Literal["connectors", "skills", "filesystem", "tool_exposure"]
    requires_opt_in: StrictBool


class PermissionTargetPolicyView(GrantModel):
    kind: GrantName
    administration: Literal["group_instance", "replacement"]
    domains: tuple[PermissionDomainView, ...]


class PermissionTargetCatalogue(GrantModel):
    targets: tuple[PermissionTargetPolicyView, ...]


class CapabilityRequest(GrantModel):
    connector_id: Nonblank
    capability_kind: CapabilityKind
    capability_key: Nonblank

    def to_ref(self) -> ConnectorCapabilityRef:
        return ConnectorCapabilityRef(self.connector_id, self.capability_kind, self.capability_key)


class ReplaceConnectorGrantsRequest(GrantModel):
    expected_revision: Revision
    direct: Annotated[tuple[CapabilityRequest, ...], AfterValidator(_distinct)]


Capabilities = Annotated[tuple[ConnectorCapabilityRef, ...], AfterValidator(_distinct)]


class GroupTargetView(GrantModel):
    target: GrantTarget
    group_id: str


class GroupConnectorView(GroupTargetView):
    connectors: tuple[str, ...]
    direct: Capabilities


class GroupSkillView(GroupTargetView):
    can_edit: StrictBool
    items: tuple[SkillGrantCatalogueItem, ...]


class GroupFilesystemView(GroupTargetView):
    can_edit: StrictBool
    namespaces: tuple[GroupNamespaceRow, ...]
    nodes: tuple[GroupGrantAssignment[FilesystemNodeResource, FilesystemGrantAction], ...]


class GroupExposureView(GroupTargetView):
    providers: tuple[GroupProviderView, ...]
    overrides: tuple[GroupConnectorOverride, ...]


class InheritedConnectorGrants(GroupInstance):
    capabilities: Capabilities


class ConnectorGrantView(GrantModel):
    target: GrantTarget
    revision: Revision
    direct: Capabilities
    inherited: Annotated[tuple[InheritedConnectorGrants, ...], AfterValidator(_memberships)]

    @classmethod
    def from_snapshot(cls, target: GrantTarget, snapshot: ConnectorGrantSnapshot) -> Self:
        if snapshot.target != target:
            raise ValueError("Unexpected permission target")
        return cls(
            target=target,
            revision=snapshot.revision,
            direct=snapshot.direct,
            inherited=tuple(
                InheritedConnectorGrants(
                    group_id=membership.group_id,
                    instance_id=membership.instance_id,
                    capabilities=permissions.capabilities,
                )
                for membership, permissions in zip(
                    snapshot.memberships, snapshot.inherited, strict=True
                )
            ),
        )


def _namespace_assignment(value: object) -> object:
    if not isinstance(value, dict) or not isinstance(raw := value.get("namespace_id"), str):
        raise ValueError("Expected a namespace ID")
    namespace_id = UUID(raw)
    if str(namespace_id) != raw:
        raise ValueError("Expected a canonical namespace ID")
    return {**value, "namespace_id": namespace_id}


class ReplaceFilesystemGrantsRequest(GrantModel):
    expected_etag: Etag
    enabled: StrictBool
    node_shares_enabled: StrictBool
    direct: tuple[Annotated[NamespaceAssignment, BeforeValidator(_namespace_assignment)], ...]

    @field_validator("direct")
    @classmethod
    def distinct_namespaces(cls, direct: tuple[NamespaceAssignment, ...]) -> tuple[NamespaceAssignment, ...]:
        _distinct(tuple(item.namespace_id for item in direct))
        return direct


class ActivatedGrantView(GrantModel):
    target: GrantTarget
    etag: Etag
    enabled: StrictBool
    requires_opt_in: StrictBool
    can_edit: StrictBool

    @model_validator(mode="after")
    def check_activation(self) -> Self:
        if not self.requires_opt_in and not self.enabled:
            raise ValueError("An ungated domain must be enabled")
        return self


class FilesystemGrantView(ActivatedGrantView):
    node_share_control: StrictBool
    node_shares_enabled: StrictBool
    namespaces: tuple[NamespaceAccessRow, ...]

    @model_validator(mode="after")
    def check_node_shares(self) -> Self:
        if not self.node_share_control and not self.node_shares_enabled:
            raise ValueError("Node shares must be enabled when control is unavailable")
        return self

    @field_validator("namespaces")
    @classmethod
    def check_inventory(cls, rows: tuple[NamespaceAccessRow, ...]) -> tuple[NamespaceAccessRow, ...]:
        _distinct(tuple(row.namespace_id for row in rows))
        _distinct(tuple(row.root_node_id for row in rows))
        if tuple(sorted(rows, key=lambda row: (row.name, str(row.namespace_id)))) != rows:
            raise ValueError("Unordered namespaces")
        for row in rows:
            if not row.name.strip():
                raise ValueError("Blank namespace name")
            _require_ordered(tuple(source.group_id for source in row.inherited))
            _distinct(tuple(source.instance_id for source in row.inherited))
        return rows

    @classmethod
    def from_snapshot(
        cls, target: GrantTarget, snapshot: FilesystemGrantSnapshot, *, can_edit: bool,
    ) -> Self:
        if snapshot.target != target:
            raise ValueError("Unexpected permission target")
        return cls(
            target=target,
            etag=snapshot.etag,
            enabled=snapshot.enabled,
            requires_opt_in=snapshot.requires_opt_in,
            can_edit=can_edit,
            node_share_control=snapshot.node_share_control,
            node_shares_enabled=snapshot.node_shares_enabled,
            namespaces=snapshot.namespaces,
        )


class SkillRequest(SkillRef):
    @field_validator("source_id", mode="before")
    @classmethod
    def canonical_uuid(cls, value: object) -> UUID:
        if not isinstance(value, str) or str(source_id := UUID(value)) != value:
            raise ValueError("Expected a canonical source ID")
        return source_id


class ReplaceSkillGrantsRequest(GrantModel):
    expected_etag: Etag
    enabled: StrictBool
    direct: Annotated[tuple[SkillRequest, ...], AfterValidator(_distinct)]


Skills = Annotated[tuple[SkillRef, ...], AfterValidator(_distinct)]


class InheritedSkillView(GroupInstance):
    skills: Skills


class SkillGrantView(ActivatedGrantView):
    items: tuple[PublishedSkillMetadata, ...]
    direct: Skills
    inherited: Annotated[tuple[InheritedSkillView, ...], AfterValidator(_memberships)]
    effective: Skills

    @field_validator("items")
    @classmethod
    def distinct_items(cls, items: tuple[PublishedSkillMetadata, ...]) -> tuple[PublishedSkillMetadata, ...]:
        _distinct(tuple((item.source_id, item.name) for item in items))
        return items

    @classmethod
    def from_snapshot(
        cls, target: GrantTarget, snapshot: SkillGrantSnapshot, *, can_edit: bool,
    ) -> Self:
        if snapshot.target != target:
            raise ValueError("Unexpected permission target")
        return cls(
            target=target,
            etag=snapshot.etag,
            enabled=snapshot.enabled,
            requires_opt_in=snapshot.requires_opt_in,
            can_edit=can_edit,
            items=snapshot.items,
            direct=snapshot.direct,
            inherited=tuple(
                InheritedSkillView.model_validate(group, from_attributes=True)
                for group in snapshot.inherited
            ),
            effective=snapshot.effective,
        )


class ExposureOverrideModel(GrantModel):
    provider_key: ConnectorProviderKey
    mode: ExposureMode


class ReplaceTargetExposureRequest(GrantModel):
    expected_etag: Etag
    enabled: StrictBool
    overrides: tuple[ExposureOverrideModel, ...]

    @field_validator("overrides")
    @classmethod
    def distinct_providers(
        cls, overrides: tuple[ExposureOverrideModel, ...],
    ) -> tuple[ExposureOverrideModel, ...]:
        _distinct(tuple(item.provider_key for item in overrides))
        return overrides


def _require_ordered(keys: tuple[str, ...]) -> None:
    if keys != tuple(sorted(set(keys))):
        raise ValueError("Expected sorted unique grant evidence")


class ExposureGroupView(GroupInstance):
    group_id: Nonblank
    mode: ExposureMode
    inherited_default: StrictBool


class ExposureOperationView(GrantModel):
    operation: Nonblank
    direct_grant: StrictBool
    groups: tuple[ExposureGroupView, ...]
    mode: ExposureMode
    source: Literal["enforced_direct", "target", "groups", "default"]

    @field_validator("groups")
    @classmethod
    def ordered_groups(cls, groups: tuple[ExposureGroupView, ...]) -> tuple[ExposureGroupView, ...]:
        _require_ordered(tuple(group.group_id for group in groups))
        _distinct(tuple(group.instance_id for group in groups))
        return groups


class ExposureProviderView(GrantModel):
    provider_key: ConnectorProviderKey
    display_name: Nonblank
    available: StrictBool
    direct_only: StrictBool
    default_mode: ExposureMode
    operations: tuple[ExposureOperationView, ...]

    @model_validator(mode="after")
    def check_inventory(self) -> Self:
        _require_ordered(tuple(item.operation for item in self.operations))
        if self.available != bool(self.operations):
            raise ValueError("Unexpected provider availability")
        if not self.available and self.display_name != self.provider_key:
            raise ValueError("Unavailable provider metadata")
        return self


class TargetExposureView(ActivatedGrantView):
    overrides: tuple[ExposureOverrideModel, ...]
    providers: tuple[ExposureProviderView, ...]

    @model_validator(mode="after")
    def check_providers(self) -> Self:
        choices = tuple(item.provider_key for item in self.overrides)
        providers = tuple(item.provider_key for item in self.providers)
        _require_ordered(choices)
        _require_ordered(providers)
        unavailable = {item.provider_key for item in self.providers if not item.available}
        if not unavailable <= set(choices) <= set(providers):
            raise ValueError("Incomplete provider inventory")
        return self

    @classmethod
    def from_snapshot(
        cls, target: GrantTarget, snapshot: TargetExposureSnapshot, *, can_edit: bool,
    ) -> Self:
        if snapshot.target != target:
            raise ValueError("Unexpected permission target")
        return cls.model_validate({
            "target": target,
            "etag": snapshot.etag,
            "enabled": snapshot.enabled,
            "requires_opt_in": snapshot.requires_opt_in,
            "can_edit": can_edit,
            "overrides": snapshot.overrides,
            "providers": snapshot.providers,
        }, from_attributes=True)
