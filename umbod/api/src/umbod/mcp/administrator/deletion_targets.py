import json
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from umbod.core.administrator.connector_deletion import DeletionRejected, PreparedConnectorDeletion
from umbod.core.administrator.deletion_reviews import Attempt
from umbod.core.administrator.deletion_reviews.models import PreparedDeletion
from umbod.core.administrator.models import PortableReference
from umbod.core.filesystem.namespaces import NamespaceDeletionRejection, PreparedNamespaceDeletion
from umbod.core.groups import GroupDeletionRejection, GroupInstance, GroupRevision, PreparedGroupDeletion
from umbod.mcp.connector_setup_contracts import DownstreamReference
from umbod.mcp.elicitation import ConfirmationOperation
from umbod.review_descriptors import ACTION_REVIEW, DELETION, ReviewDescriptor

from .operation_inputs import OperationInput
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

    def matches(self, target: PreparedDeletion) -> bool:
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

    def matches(self, target: PreparedDeletion) -> bool:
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

    def matches(self, target: PreparedDeletion) -> bool:
        return (
            isinstance(target, PreparedNamespaceDeletion) and self.namespace_id == target.details.policy.id
            and self.expected_revision == target.details.policy.revision
            and self.expected_root_revision == target.details.root_revision
        )


type DeletionRequest = DeleteConnector | DeleteGroup | DeleteNamespace


class NamespaceDeletionBinding(OperationInput):
    namespace_id: UUID
    root_node_id: UUID
    expected_revision: int = Field(strict=True, ge=1)
    expected_root_revision: int = Field(strict=True, ge=1)


class GroupDeletionBinding(GroupInstance):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    expected_revision: GroupRevision


def binding(target: PreparedDeletion) -> PreparedConnectorDeletion | GroupDeletionBinding | NamespaceDeletionBinding:
    if isinstance(target, PreparedConnectorDeletion):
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
    if isinstance(target, PreparedGroupDeletion):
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
