from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, JsonValue, TypeAdapter, WithJsonSchema

from umbod.core.connectors.portable.draft_validation.models import (
    AbsentOutputSchema, DeclaredOutputSchema, PortableToolDescription,
)
from umbod.proxies import Model
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedConfigurationField,
    ManagedConnectorConfiguration,
    ManagedConnectorSummary,
    ManagedToolInventory,
    ManagedToolInventoryAvailable,
    SavedConfiguration,
)
from umbod.core.connectors.portable.managed.configuration_schema import (
    MAX_CONFIGURATION_FIELDS, MAX_HTTP_TARGETS,
)
from umbod.core.connectors.portable.managed.http_authentication import (
    BearerPortableHttp, HeaderTokenPortableHttp, OAuth2PortableHttp, PortableHttpAuthentication,
    PortableHttpAuthenticationMetadata, PortableHttpAuthenticationSnapshot, PortableHttpOrigin,
    PortableOAuth2Scopes, PortableTokenEndpoint, UnauthenticatedPortableHttp,
)
from umbod.core.connectors.portable.managed.revision_comparison import (
    ConfigurationRetention, ContractBlocker, ToolBlockerCode, ToolContractChange, ToolContractField,
    ToolPolicyBlocker, UnchangedConfigurationSchema,
)
from umbod.core.connectors.portable.managed.revision_dependencies import RevisionDependencies
from umbod.core.connectors.portable.managed.revision_review import PortableRevisionReviewReport, PortableRevisionStatus


class InspectRevisionInput(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    candidate_revision_id: UUID = Field(strict=False)
    expected_active_revision_id: UUID = Field(strict=False)


TargetAuthentication = Annotated[
    PortableHttpAuthentication,
    Field(discriminator="authentication_type"),
    WithJsonSchema({"oneOf": [
        UnauthenticatedPortableHttp.model_json_schema(),
        BearerPortableHttp.model_json_schema(),
        HeaderTokenPortableHttp.model_json_schema(),
        OAuth2PortableHttp.model_json_schema(),
    ]}),
]


class ApplyRevisionInput(InspectRevisionInput):
    review_id: str = Field(default_factory=str, pattern=r"^[a-f0-9]{64}$")
    http_authentication: dict[
        Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")], TargetAuthentication,
    ] = Field(default_factory=dict, max_length=MAX_HTTP_TARGETS, repr=False)


class ActiveRevisionResponse(Model):
    active_revision_id: UUID


class PutUnauthenticatedPortableHttpInput(UnauthenticatedPortableHttp):
    expected_active_revision_id: UUID = Field(strict=False)


class PutBearerPortableHttpInput(BearerPortableHttp):
    expected_active_revision_id: UUID = Field(strict=False)


class PutHeaderTokenPortableHttpInput(HeaderTokenPortableHttp):
    expected_active_revision_id: UUID = Field(strict=False)


class PutOAuth2PortableHttpInput(OAuth2PortableHttp):
    expected_active_revision_id: UUID = Field(strict=False)


PORTABLE_HTTP_AUTHENTICATION_INPUT = TypeAdapter(Annotated[
    PutUnauthenticatedPortableHttpInput | PutBearerPortableHttpInput | PutHeaderTokenPortableHttpInput | PutOAuth2PortableHttpInput,
    Field(discriminator="authentication_type"),
])


class StaticAuthenticationMetadata(Model):
    origin: PortableHttpOrigin
    authentication_type: Literal["none", "bearer", "header_token"]


class OAuth2AuthenticationMetadata(Model):
    origin: PortableHttpOrigin
    authentication_type: Literal["oauth2"]
    token_endpoint: PortableTokenEndpoint
    scopes: PortableOAuth2Scopes


def _metadata_response(metadata: PortableHttpAuthenticationMetadata) -> StaticAuthenticationMetadata | OAuth2AuthenticationMetadata | None:
    if metadata.authentication_type == "oauth2":
        if metadata.token_endpoint is None:
            return None
        return OAuth2AuthenticationMetadata.model_validate(metadata, from_attributes=True)
    return StaticAuthenticationMetadata(origin=metadata.origin, authentication_type=metadata.authentication_type)


class PortableHttpAuthenticationTargetResponse(Model):
    target_id: str
    description: str
    token_headers: dict[str, str]
    authentication_requirement: Literal["unspecified", "none", "bearer", "oauth2"]
    scopes: PortableOAuth2Scopes
    authentication: StaticAuthenticationMetadata | OAuth2AuthenticationMetadata | Literal[None]
    credentials_unavailable: bool = Field(exclude_if=lambda value: not value)


class PortableHttpAuthenticationResponse(Model):
    active_revision_id: UUID
    targets: tuple[PortableHttpAuthenticationTargetResponse, ...]


def http_authentication_response(snapshot: PortableHttpAuthenticationSnapshot) -> PortableHttpAuthenticationResponse:
    return PortableHttpAuthenticationResponse(
        active_revision_id=snapshot.active_revision_id,
        targets=tuple(
            PortableHttpAuthenticationTargetResponse(
                target_id=target.target_id, description=target.description, token_headers=target.token_headers,
                authentication_requirement=target.authentication, scopes=target.scopes,
                authentication=(
                    _metadata_response(snapshot.configured[target.target_id].authentication)
                    if target.target_id in snapshot.configured and snapshot.configured[target.target_id].available else None
                ),
                credentials_unavailable=target.target_id in snapshot.configured and not snapshot.configured[target.target_id].available,
            )
            for target in snapshot.targets
        ),
    )


class RevisionStatusResponse(Model):
    active_revision_id: UUID
    candidate_revision_id: UUID | Literal[None]
    published: bool
    authoring_enabled: bool


def revision_status_response(status: PortableRevisionStatus) -> RevisionStatusResponse:
    return RevisionStatusResponse(
        active_revision_id=status.active_revision_id,
        candidate_revision_id=status.candidate if isinstance(status.candidate, UUID) else None,
        published=status.published,
        authoring_enabled=status.authoring_enabled,
    )


class RevisionDescriptionChange(Model):
    field: Literal["description"]
    before: str
    after: str


class RevisionInputSchemaChange(Model):
    field: Literal["input_schema"]
    before: dict[str, JsonValue]
    after: dict[str, JsonValue]


type RevisionOutputDeclaration = dict[str, JsonValue] | Literal[None]


class RevisionOutputSchemaChange(Model):
    field: Literal["output_schema"]
    before: RevisionOutputDeclaration
    after: RevisionOutputDeclaration


type RevisionToolFieldChange = Annotated[
    RevisionDescriptionChange | RevisionInputSchemaChange | RevisionOutputSchemaChange,
    Field(discriminator="field"),
]


class RevisionToolChange(Model):
    operation_name: str
    fields: tuple[RevisionToolFieldChange, ...]


class RevisionToolsComparison(Model):
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[RevisionToolChange, ...]


class RevisionConfigurationComparison(Model):
    schema_changed: bool
    saved_configuration: ConfigurationRetention


class RevisionContractBlocker(Model):
    code: ContractBlocker


class RevisionOperationBlocker(Model):
    code: ToolBlockerCode | Literal["ask_policy"]
    operation_name: str


class RevisionReviewResponse(Model):
    active_revision_id: UUID
    candidate_revision_id: UUID
    tools: RevisionToolsComparison
    configuration: RevisionConfigurationComparison
    blockers: tuple[RevisionContractBlocker | RevisionOperationBlocker, ...]
    prompts: Literal["unsupported"]
    resources: Literal["unsupported"]
    runtime_checks: Literal["not_run"]
    dependencies: RevisionDependencies | Literal[None] = Field(default=None, exclude_if=lambda value: value is None)


def revision_review_response(report: PortableRevisionReviewReport) -> RevisionReviewResponse:
    comparison = report.comparison
    return RevisionReviewResponse(
        active_revision_id=report.active_revision_id,
        candidate_revision_id=report.candidate_revision_id,
        tools=RevisionToolsComparison(
            added=tuple(tool.operation_name for tool in comparison.tools.added),
            removed=tuple(tool.operation_name for tool in comparison.tools.removed),
            changed=tuple(_tool_change_response(change) for change in comparison.tools.changed),
        ),
        configuration=RevisionConfigurationComparison(
            schema_changed=not isinstance(comparison.configuration.schema_change, UnchangedConfigurationSchema),
            saved_configuration=comparison.configuration.saved_configuration,
        ),
        blockers=(
            *(_blocker_response(blocker) for blocker in comparison.blockers),
            *(RevisionOperationBlocker(code="ask_policy", operation_name=name) for name in report.ask_operation_names),
        ),
        prompts=comparison.prompts,
        resources=comparison.resources,
        runtime_checks=comparison.runtime_checks,
        dependencies=report.dependencies if isinstance(report.dependencies, RevisionDependencies) else None,
    )


def _blocker_response(blocker: ContractBlocker | ToolPolicyBlocker) -> RevisionContractBlocker | RevisionOperationBlocker:
    if isinstance(blocker, ToolPolicyBlocker):
        return RevisionOperationBlocker(code=blocker.code, operation_name=blocker.operation_name)
    return RevisionContractBlocker(code=blocker)


def _tool_change_response(change: ToolContractChange) -> RevisionToolChange:
    return RevisionToolChange(
        operation_name=change.before.operation_name,
        fields=tuple(_tool_field_response(change, field) for field in change.fields),
    )


def _tool_field_response(change: ToolContractChange, field: ToolContractField) -> RevisionToolFieldChange:
    before, after = change.before, change.after
    match field:
        case "description":
            return RevisionDescriptionChange(field=field, before=before.description, after=after.description)
        case "input_schema":
            return RevisionInputSchemaChange(field=field, before=before.input_schema, after=after.input_schema)
        case "output_schema":
            return RevisionOutputSchemaChange(
                field=field, before=_output_schema(before.output_schema), after=_output_schema(after.output_schema),
            )


def _output_schema(output: AbsentOutputSchema | DeclaredOutputSchema) -> RevisionOutputDeclaration:
    return output.json_schema if isinstance(output, DeclaredOutputSchema) else None


class ConnectorList(Model):
    connectors: tuple[ManagedConnectorSummary, ...]


class AvailableToolsResponse(Model):
    status: Literal["available"]
    tools: tuple[PortableToolDescription, ...]


class UnavailableToolsResponse(Model):
    status: Literal["unavailable"]


type ConnectorToolsResponse = Annotated[
    AvailableToolsResponse | UnavailableToolsResponse,
    Field(discriminator="status"),
]


def tool_inventory_response(inventory: ManagedToolInventory) -> ConnectorToolsResponse:
    if isinstance(inventory, ManagedToolInventoryAvailable):
        return AvailableToolsResponse(status="available", tools=inventory.tools)
    return UnavailableToolsResponse(status="unavailable")


class _ConnectorWithFields(Model):
    connector: ManagedConnectorSummary
    fields: tuple[ManagedConfigurationField, ...]


class SavedConnectorConfigurationResponse(_ConnectorWithFields):
    configuration: dict[str, str] = Field(repr=False)


class UnconfiguredConnectorResponse(_ConnectorWithFields):
    configuration: Literal[None]


type ConnectorConfigurationResponse = (
    SavedConnectorConfigurationResponse | UnconfiguredConnectorResponse
)


def configuration_response(
    managed: ManagedConnectorConfiguration,
) -> ConnectorConfigurationResponse:
    saved = managed.configuration
    if isinstance(saved, SavedConfiguration):
        return SavedConnectorConfigurationResponse(
            connector=managed.connector,
            fields=managed.fields,
            configuration=saved.values,
        )
    return UnconfiguredConnectorResponse(
        connector=managed.connector, fields=managed.fields, configuration=None
    )


class ConfigurationInput(Model):
    model_config = ConfigDict(extra="forbid", strict=True)

    configuration: Annotated[
        dict[str, Annotated[object, WithJsonSchema({"type": "string"})]],
        Field(max_length=MAX_CONFIGURATION_FIELDS, repr=False),
    ]
