import json
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from pydantic import ConfigDict, Field
from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from umbod.core.administrator.connectors.deletion import DeletionRejected, PreparedConnectorDeletion
from umbod.core.administrator.action_reviews import Attempt
from umbod.core.administrator.action_reviews.models import PreparedAction
from umbod.core.administrator.models import AdministratorModel, PortableReference
from umbod.core.connectors.portable.managed.binding_deletion import BindingFailure, PreparedBindingDeletion
from umbod.core.connectors.portable.managed.binding_management import BindingSelection
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
from umbod.core.filesystem.namespaces import NamespaceDeletionRejection, PreparedNamespaceDeletion
from umbod.core.groups import GroupDeletionRejection, GroupInstance, GroupRevision, PreparedGroupDeletion
from umbod.core.identity.portable import managed_id_from_permission_id, portable_permission_id
from umbod.core.skills.deletion import SourceDeletionFailure, SourceDeletionTarget
from umbod.core.system_settings.provider_group_mappings import (
    EffectiveProviderGroupMappings, PreparedMappingReset, ProviderGroupMappingsRevisionConflict, ResetProviderGroupMappings,
)
from umbod.mcp.connector_setup_contracts import DownstreamReference
from umbod.mcp.elicitation import ConfirmationOperation
from umbod.review_descriptors import ACTION_REVIEW, DELETION, ReviewDescriptor

from .operation_inputs import OperationInput, VersionedSource
from .services import DeletionServices


DeletableConnector = Annotated[DownstreamReference | PortableReference, Field(discriminator="connector_kind")]


class DeleteConnector(OperationInput):
    operation: Literal["delete_connector"] = Field(
        description="Permanently delete a downstream MCP or managed portable connector after explicit human confirmation."
    )
    connector: DeletableConnector = Field(description="Exact downstream_mcp or portable reference from list_connectors.")
    descriptor: ClassVar[ReviewDescriptor] = DELETION
    confirmation: ClassVar[ConfirmationOperation] = ConfirmationOperation(
        tool_name="admin_apply", purpose="admin_delete_connector:v1",
        request_key="admin_delete_connector_approval", nonce_prefix="admin-delete-connector",
    )
    error_prefix: ClassVar[str] = "connector_deletion"
    inventory: ClassVar[str] = "list_connectors"

    async def prepare(self, services: DeletionServices) -> PreparedConnectorDeletion | DeletionRejected:
        return await services.connectors.prepare(self.connector.connector_kind, self.connector.connector_id)

    def matches(self, target: PreparedAction) -> bool:
        return (
            isinstance(target, PreparedConnectorDeletion) and self.connector.connector_kind == target.connector_kind
            and self.connector.connector_id == target.connector_id
        )


class DeleteGroup(OperationInput):
    operation: Literal["delete_group"] = Field(
        description="Permanently delete one unused, unmapped Umbod group after explicit human confirmation."
    )
    group_id: str = Field(description="Exact group ID from list_groups, without trimming.")
    expected_revision: GroupRevision = Field(description="Current revision from list_groups.")
    descriptor: ClassVar[ReviewDescriptor] = ACTION_REVIEW
    confirmation: ClassVar[ConfirmationOperation] = ConfirmationOperation(
        tool_name="admin_apply", purpose="admin_delete_group:v1",
        request_key="admin_delete_group_approval", nonce_prefix="admin-delete-group",
    )
    error_prefix: ClassVar[str] = "group_deletion"
    inventory: ClassVar[str] = "list_groups"

    async def prepare(self, services: DeletionServices) -> PreparedGroupDeletion | GroupDeletionRejection:
        return await services.reviews.prepare_group(self.group_id, self.expected_revision)

    def matches(self, target: PreparedAction) -> bool:
        return (
            isinstance(target, PreparedGroupDeletion) and self.group_id == target.group.group_id
            and self.expected_revision == target.group.revision
        )


class DeleteNamespace(OperationInput):
    operation: Literal["delete_namespace"] = Field(
        description="Permanently delete an empty shared namespace after explicit human confirmation."
    )
    namespace_id: UUID = Field(description="Shared namespace UUID from list_namespaces, not its root node ID.")
    expected_revision: int = Field(strict=True, ge=1, description="Current revision from list_namespaces.")
    expected_root_revision: int = Field(strict=True, ge=1, description="Current root_revision from list_namespaces.")
    descriptor: ClassVar[ReviewDescriptor] = ACTION_REVIEW
    confirmation: ClassVar[ConfirmationOperation] = ConfirmationOperation(
        tool_name="admin_apply", purpose="admin_delete_namespace:v1",
        request_key="admin_delete_namespace_approval", nonce_prefix="admin-delete-namespace",
    )
    error_prefix: ClassVar[str] = "namespace_deletion"
    inventory: ClassVar[str] = "list_namespaces"

    async def prepare(self, services: DeletionServices) -> PreparedNamespaceDeletion | NamespaceDeletionRejection:
        return await services.reviews.prepare_namespace(self.namespace_id, self.expected_revision, self.expected_root_revision)

    def matches(self, target: PreparedAction) -> bool:
        return (
            isinstance(target, PreparedNamespaceDeletion) and self.namespace_id == target.details.policy.id
            and self.expected_revision == target.details.policy.revision
            and self.expected_root_revision == target.details.root_revision
        )


class DeleteSource(VersionedSource):
    operation: Literal["delete_skill_source"] = Field(description="Permanently remove a source, its snapshots and grants after fresh human confirmation.")
    descriptor: ClassVar[ReviewDescriptor] = ACTION_REVIEW
    confirmation: ClassVar[ConfirmationOperation] = ConfirmationOperation(
        tool_name="admin_apply", purpose="admin_delete_skill_source:v1",
        request_key="admin_delete_skill_source_approval", nonce_prefix="admin-delete-skill-source",
    )
    error_prefix: ClassVar[str] = "skill_source_deletion"
    inventory: ClassVar[str] = "list_skill_sources and read_skill_source"

    async def prepare(self, services: DeletionServices) -> SourceDeletionTarget | SourceDeletionFailure:
        return await services.reviews.prepare_skill_source(self.source_id, self.expected_configuration_version)

    def matches(self, target: PreparedAction) -> bool:
        return (
            isinstance(target, SourceDeletionTarget) and self.source_id == target.source_id
            and self.expected_configuration_version == target.configuration_version
        )


class TargetIdentity(AdministratorModel):
    kind: TargetKindId = Field(min_length=1, description="Exact target kind from read_connector_configuration.")
    target_id: str = Field(min_length=1, description="Exact target ID within that kind.")


class BindingRemoval(AdministratorModel):
    target: TargetIdentity
    expected_active_revision_id: UUID = Field(description="active_revision_id from the same inspection.")
    expected_binding_version: UUID = Field(description="Saved binding version for this target from the same inspection.")


class DeleteBinding(OperationInput):
    operation: Literal["update_connector_configuration"]
    connector: PortableReference = Field(description="Exact portable reference from read_connector_configuration.")
    delete_portable_target_binding: BindingRemoval
    descriptor: ClassVar[ReviewDescriptor] = ACTION_REVIEW
    confirmation: ClassVar[ConfirmationOperation] = ConfirmationOperation(
        tool_name="admin_apply", purpose="admin_delete_portable_target_binding:v1",
        request_key="admin_delete_portable_target_binding_approval", nonce_prefix="admin-delete-portable-target-binding",
    )
    error_prefix: ClassVar[str] = "portable_binding_deletion"
    inventory: ClassVar[str] = "read_connector_configuration"

    async def prepare(self, services: DeletionServices) -> PreparedBindingDeletion | BindingFailure:
        removal = self.delete_portable_target_binding
        return await services.reviews.prepare_binding(BindingSelection(
            managed_id_from_permission_id(self.connector.connector_id), removal.expected_active_revision_id,
            TargetRef(removal.target.kind, removal.target.target_id), removal.expected_binding_version,
        ))

    def matches(self, target: PreparedAction) -> bool:
        return isinstance(target, PreparedBindingDeletion) and self == binding(target)


class ResetMappings(OperationInput):
    operation: Literal["update_provider_group_mappings"] = Field(
        description="Permanently delete a stored mapping override after direct human confirmation."
    )
    reset: ResetProviderGroupMappings = Field(
        description="Supply reset instead of change with the revision from read_provider_group_mappings."
    )
    descriptor: ClassVar[ReviewDescriptor] = ACTION_REVIEW
    confirmation: ClassVar[ConfirmationOperation] = ConfirmationOperation(
        tool_name="admin_apply", purpose="admin_reset_provider_group_mappings:v1",
        request_key="admin_reset_provider_group_mappings_approval", nonce_prefix="admin-reset-provider-group-mappings",
    )
    error_prefix: ClassVar[str] = "provider_group_mappings_reset"
    inventory: ClassVar[str] = "read_provider_group_mappings"

    async def prepare(
        self, services: DeletionServices,
    ) -> PreparedMappingReset | EffectiveProviderGroupMappings | ProviderGroupMappingsRevisionConflict:
        return await services.reviews.prepare_mapping_reset(self.reset.expected_revision)

    def matches(self, target: PreparedAction) -> bool:
        return isinstance(target, PreparedMappingReset) and self == binding(target)


type DeletionRequest = DeleteConnector | DeleteGroup | DeleteNamespace | DeleteSource | DeleteBinding | ResetMappings


class NamespaceDeletionBinding(OperationInput):
    namespace_id: UUID
    root_node_id: UUID
    expected_revision: int = Field(strict=True, ge=1)
    expected_root_revision: int = Field(strict=True, ge=1)


class GroupDeletionBinding(GroupInstance):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    expected_revision: GroupRevision


def binding(
    target: PreparedAction,
) -> PreparedConnectorDeletion | GroupDeletionBinding | NamespaceDeletionBinding | SourceDeletionTarget | DeleteBinding | ResetMappings:
    if isinstance(target, PreparedMappingReset):
        return ResetMappings(
            operation="update_provider_group_mappings",
            reset=ResetProviderGroupMappings(operation="reset", expected_revision=target.override.revision),
        )
    if isinstance(target, PreparedBindingDeletion):
        return DeleteBinding(
            operation="update_connector_configuration",
            connector=PortableReference(connector_kind="portable", connector_id=portable_permission_id(target.connector_id)),
            delete_portable_target_binding=BindingRemoval(
                target=TargetIdentity(kind=HTTP_INVENTORY.kind, target_id=target.target_id),
                expected_active_revision_id=target.active_revision_id, expected_binding_version=target.version,
            ),
        )
    if isinstance(target, (PreparedConnectorDeletion, SourceDeletionTarget)):
        return target
    if isinstance(target, PreparedNamespaceDeletion):
        policy = target.details.policy
        return NamespaceDeletionBinding(
            namespace_id=policy.id, root_node_id=policy.root_node_id,
            expected_revision=policy.revision, expected_root_revision=target.details.root_revision,
        )
    return GroupDeletionBinding(
        group_id=target.group.group_id, instance_id=target.instance_id, expected_revision=target.group.revision,
    )


def prompt(attempt: Attempt) -> str:
    target = attempt.target
    if isinstance(target, PreparedMappingReset):
        override = target.override
        pairs = json.dumps(override.model_dump(mode="json")["mappings"])
        question = (
            f"Permanently reset provider group mappings from {override.source.value} "
            f"(revision {override.revision}) to the empty built-in default? "
            f"Affected pairs ({len(override.mappings)}): {pairs}."
        )
    elif isinstance(target, PreparedBindingDeletion):
        question = (
            f"Permanently remove the saved binding for target {json.dumps(target.target_id)} of kind \"http\" "
            f"from connector {portable_permission_id(target.connector_id)} (revision {target.active_revision_id}, binding {target.version})?"
        )
    elif isinstance(target, SourceDeletionTarget):
        question = (
            f"Permanently delete skill source {json.dumps(target.name)} with ID {target.source_id} "
            f"(configuration version {target.configuration_version}, pending preview {target.pending}, "
            f"publication version {target.publication_version}, 0 means unpublished, {target.grant_count} skill grants)?"
        )
    elif isinstance(target, PreparedGroupDeletion):
        group = target.group
        question = (
            f"Permanently delete Umbod group {json.dumps(group.label)} "
            f"(ID {json.dumps(group.group_id)}, revision {group.revision})?"
        )
    elif isinstance(target, PreparedNamespaceDeletion):
        policy = target.details.policy
        question = (
            f"Permanently delete shared namespace {json.dumps(policy.name)} "
            f"(UUID {policy.id}, policy revision {policy.revision}, root revision {target.details.root_revision})?"
        )
    else:
        state = "published" if target.published else "unpublished"
        question = (
            f"Permanently delete the {state} {target.connector_kind} connector {json.dumps(target.display_name)} "
            f"(ID {json.dumps(target.connector_id)}) from Umbod?"
        )
    return f"{question} {' '.join(attempt.review.consequences)} Review ID: {attempt.interaction_id}."
