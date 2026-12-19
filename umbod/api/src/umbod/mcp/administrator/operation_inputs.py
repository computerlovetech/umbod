from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, StringConstraints, WithJsonSchema, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from umbod.proxies import Model
from umbod.core.administrator import PatchGroupPermissions, SearchObservedUsers
from umbod.core.administrator.models import InventoryReference, PortableReference
from umbod.core.administrator.connector_configuration.models import SetCapabilityActivation, SetToolExposure
from umbod.core.administrator.grant_assignments import GrantSelection
from umbod.core.administrator.connector_configuration import (
    ConnectorDesiredState,
)
from umbod.core.connectors.downstream_mcp.personal.tools.activation import PersonalToolActivation
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace,
    SaveSharedNamespace,
    SaveSharedNamespaceDescription,
)
from umbod.core.groups.models import GroupDescription, GroupLabel, GroupRevision, RegisterGroupMetadata, UpdateGroupMetadata
from umbod.core.mcp_registry import RegistrySearch
from umbod.core.tool_exposure import InternalProvider, ProviderExposure
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorPermissionUpdate,
)

__all__ = [
    "ApplyOperation",
    "CreateGroup",
    "CreateNamespace",
    "DeleteGroup",
    "DiscoverOperation",
    "InspectOperation",
    "ListConnectors",
    "ListGroups",
    "ListNamespaces",
    "ListPermissionTargets",
    "ReadConnector",
    "ReadGroupPermissions",
    "ReadPersonalTools",
    "UpdatePersonalTools",
    "SearchMcpRegistry",
    "SearchUsers",
    "SetConnectorPublication",
    "UpdateConnector",
    "UpdateGroup",
    "UpdateGroupPermissions",
    "UpdateNamespace",
]


class _OperationInput(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ListConnectors(_OperationInput):
    operation: Literal["list_connectors"] = Field(
        description="List connectors and their kind and ID for configuration calls."
    )


class ListGroups(_OperationInput):
    operation: Literal["list_groups"] = Field(
        description="List registered groups and their exact group IDs."
    )


class ListPermissionTargets(_OperationInput):
    operation: Literal["list_permission_targets"] = Field(
        description="List assignable connectors and capabilities. Tool read-only hints are advisory; "
        "an unknown hint does not establish that a tool only reads."
    )


class SearchMcpRegistry(RegistrySearch):
    operation: Literal["search_mcp_registry"] = Field(
        description="Find active remote MCP servers in the official public registry. Send only public search terms "
        "(3–256 characters after trimming). Use the same term and the previous next_cursor as cursor for another "
        "page, even if the filtered page was empty. An empty next_cursor ends the search."
    )


class SearchUsers(SearchObservedUsers):
    query: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
        WithJsonSchema(
            {"type": "string", "pattern": r"^\s*\S(?:[\s\S]{0,198}\S)?\s*$"}
        ),
    ] = Field(
        description="Name or email substring, 1–200 characters after trimming surrounding whitespace."
    )

    operation: Literal["search_users"] = Field(
        description="Search observed users by case-insensitive substring of name or email. "
        "Leading and trailing whitespace in the required query is removed before validation."
    )


class ListNamespaces(_OperationInput):
    operation: Literal["list_namespaces"] = Field(
        description="List shared namespaces, including their IDs and current revisions."
    )


class ReadConnector(_OperationInput):
    operation: Literal["read_connector_configuration"] = Field(
        description="Read one connector's current configurable state. Includes publication_state, can_publish and diagnostic for every kind, never runtime inputs."
    )
    connector: InventoryReference = Field(
        description="Exact connector kind and ID returned by list_connectors."
    )


class ReadInternalExposure(_OperationInput):
    operation: Literal["read_internal_tool_exposure"] = Field(
        description="Inspect the exposure mode and group overrides for one built-in tool provider."
    )
    provider: InternalProvider = Field(description="Built-in provider, not a connector ID.")


class UpdateInternalExposure(_OperationInput):
    operation: Literal["update_internal_tool_exposure"] = Field(
        description="Replace a built-in provider's exposure without changing permissions or enabling the feature."
    )
    provider: InternalProvider = Field(description="Provider inspected with read_internal_tool_exposure.")
    expected_revision: int = Field(strict=True, ge=0, description="Current revision from read_internal_tool_exposure.")
    policy: ProviderExposure = Field(
        description="Full replacement. Omitted fields default to Direct mode and no group overrides. "
        "Use exact registered group IDs. Direct takes precedence over Deferred, then Code Mode."
    )


class ReadPersonalTools(_OperationInput):
    operation: Literal["read_personal_tools"] = Field(
        description="Review discovered contracts, availability, activation and the current policy revision without owner details."
    )
    connector_id: str = Field(min_length=1, description="Exact connector_id from list_connectors with authorization_mode personal.")


class UpdatePersonalTools(_OperationInput):
    operation: Literal["update_personal_tools"] = Field(
        description="Activate or deactivate specific personal tool revisions. Does not grant connector or tool access."
    )
    connector_id: str = Field(min_length=1, description="Personal connector_id used for read_personal_tools.")
    expected_revision: str = Field(min_length=1, max_length=128, description="Exact revision returned by read_personal_tools.")
    operations: tuple[PersonalToolActivation, ...] = Field(
        min_length=1, max_length=256,
        description="One change per tool name. Use contract.identity.downstream_name as capability_key and the candidate fingerprint. "
        "Enable an available revision to replace the previous one, or disable the approved revision. Omitted tools stay unchanged.",
    )


def _legacy_grant_selection() -> Literal["legacy"]:
    return "legacy"


class ReadGroupPermissions(_OperationInput):
    operation: Literal["read_group_permissions"] = Field(
        description="Read stored assignments for one group, not effective access."
    )
    group_id: str = Field(
        strict=True,
        description="Exact group ID, without trimming; an empty string can identify a legacy group.",
    )
    resource_kind: GrantSelection | SkipJsonSchema[Literal["legacy"]] = Field(
        default_factory=_legacy_grant_selection,
        description="Return typed assignments for this kind, or all supported kinds with 'all'. "
        "Omit to keep the connector and capability response.",
    )

    @field_validator("resource_kind", mode="before")
    @classmethod
    def reject_explicit_legacy(cls, value: object) -> object:
        if value == "legacy":
            raise ValueError("Omit resource_kind to read legacy connector permissions")
        return value


class SetConnectorPublication(_OperationInput):
    operation: Literal["set_connector_publication"] = Field(
        description="Publish or unpublish one connector with explicit human confirmation. Does not change activation or permissions."
    )
    connector: InventoryReference = Field(description="Exact connector kind and ID returned by list_connectors.")
    publication_state: Literal["published", "unpublished"]


class UpdateConnector(_OperationInput):
    model_config = ConfigDict(json_schema_extra={
        "if": {"properties": {"connector": {"properties": {"connector_kind": {"const": "portable"}}}}},
        "then": {"properties": {"desired_state": {"properties": {"operations": {"anyOf": [
            {"items": {"properties": {"operation": {"const": "set_capability_activation"}, "capability_kind": {"const": "tool"}}}},
            {"maxItems": 1, "items": {"properties": {"operation": {"const": "set_tool_exposure"}}}},
        ]}}}}},
    })

    operation: Literal["update_connector_configuration"] = Field(
        description="Apply selected configuration operations to one connector."
    )
    connector: InventoryReference = Field(
        description="Exact connector kind and ID returned by list_connectors."
    )
    desired_state: ConnectorDesiredState = Field(
        description="Partial configuration changes. Portable supports either set_capability_activation for inspected tools "
        "or a single set_tool_exposure operation. "
        "Use capability keys and revisions from inspection. "
        "Do not repeat a target within an operation type, combine description override and restore, "
        "or submit more than one permission patch per group. Omit operations or pass an empty list "
        "to read the current configuration without changing it."
    )

    @model_validator(mode="after")
    def validate_portable_operations(self) -> "UpdateConnector":
        if isinstance(self.connector, PortableReference):
            operations = self.desired_state.operations
            if len(operations) == 1 and isinstance(operations[0], SetToolExposure):
                return self
            keys: set[str] = set()
            for item in operations:
                if not isinstance(item, SetCapabilityActivation) or item.capability_kind != "tool":
                    raise ValueError("Portable connectors support tool activations or one exposure operation separately")
                if item.capability_key in keys:
                    raise ValueError("Do not repeat a portable tool key")
                keys.add(item.capability_key)
        return self


class UpdateGroupPermissions(PatchGroupPermissions):
    model_config = ConfigDict(
        json_schema_extra={
            "not": {
                "properties": {
                    "connectors": {"maxItems": 0},
                    "capabilities": {"maxItems": 0},
                },
            }
        }
    )

    operation: Literal["update_group_permissions"] = Field(
        description="Patch permissions for the exact, nonblank group ID. Supply at least one "
        "connector or capability change and do not repeat targets. Unlisted targets are unchanged. "
        "Enabled adds a direct grant; disabled removes it, not a deny. An accepted patch can register a missing group."
    )
    connectors: tuple[ConnectorPermissionUpdate, ...] = Field(
        default=(), description="Connector IDs and their requested permission statuses."
    )
    capabilities: tuple[CapabilityPermissionUpdate, ...] = Field(
        default=(),
        description="Capability references and their requested permission statuses.",
    )


DescribedGroupLabel = Annotated[
    GroupLabel,
    WithJsonSchema({"type": "string", "maxLength": 200, "pattern": r"\S"}),
    Field(description="Nonblank display label, stored after trimming surrounding whitespace."),
]
DescribedGroupDescription = Annotated[
    GroupDescription, Field(description="Group description. Supply an empty string for no description."),
]


class CreateGroup(RegisterGroupMetadata):
    label: DescribedGroupLabel
    description: DescribedGroupDescription
    operation: Literal["create_group"] = Field(
        description="Create a new Umbod group without granting tool access or changing provider mappings. "
        "An existing exact group ID is rejected."
    )
    group_id: str = Field(pattern=r"\S", description="New nonblank group ID, stored without trimming.")


class UpdateGroup(UpdateGroupMetadata):
    label: DescribedGroupLabel
    description: DescribedGroupDescription
    operation: Literal["update_group"] = Field(
        description="Replace a group's label and description without changing its ID, grants, or mappings."
    )
    group_id: str = Field(description="Exact group ID from list_groups, without trimming.")
    expected_revision: GroupRevision = Field(description="Current revision from list_groups.")


class DeleteGroup(_OperationInput):
    operation: Literal["delete_group"] = Field(
        description="Delete one unused, unmapped group. Requires explicit human approval through MCP elicitation."
    )
    group_id: str = Field(description="Exact group ID from list_groups, without trimming.")
    expected_revision: GroupRevision = Field(description="Current revision from list_groups.")


class CreateNamespace(_OperationInput):
    operation: Literal["create_namespace"] = Field(
        description="Create a shared namespace."
    )
    namespace: CreateSharedNamespace = Field(
        description="Supply a namespace name and the initial list of group grants, with no "
        "duplicate group IDs. Use an empty list for no group grants."
    )


class UpdateNamespace(_OperationInput):
    operation: Literal["update_namespace"] = Field(
        description="Update an existing shared namespace."
    )
    namespace_id: UUID = Field(
        description="Shared namespace UUID returned by list_namespaces, not its root node ID."
    )
    namespace: SaveSharedNamespaceDescription | SaveSharedNamespace = Field(
        description="Supply the current namespace revision as expected_revision, the desired name, "
        "and the full replacement list of group grants. Unlisted group grants are removed; "
        "an empty list removes all group grants. To leave the description unchanged, omit both "
        "description and expected_root_revision. To change it, supply both description "
        "(empty string clears it) and the current root_revision as expected_root_revision."
    )


DiscoverOperation = Annotated[
    ListConnectors | ListGroups | ListPermissionTargets | SearchMcpRegistry | SearchUsers | ListNamespaces,
    Field(discriminator="operation"),
]
InspectOperation = Annotated[
    ReadConnector | ReadGroupPermissions | ReadPersonalTools | ReadInternalExposure,
    Field(discriminator="operation"),
]
ApplyOperation = Annotated[
    UpdateConnector | UpdatePersonalTools | SetConnectorPublication | UpdateGroupPermissions | CreateGroup | UpdateGroup | DeleteGroup
    | CreateNamespace | UpdateNamespace | UpdateInternalExposure,
    Field(discriminator="operation"),
]
