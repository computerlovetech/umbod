from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import Field

from umbod.core.administrator.connector_configuration.models import ConnectorReference
from umbod.core.administrator.models import SdkReference
from umbod.core.connectors.downstream_mcp.models import ConnectorDefinition, StaticBearerConnectorDefinition, StaticTokenHeaderType
from umbod.core.connectors.downstream_mcp.setup.authentication import CredentialAction
from umbod.core.connectors.downstream_mcp.setup.inspection import inspect_downstream_setup
from umbod.core.connectors.sdk.managed.binding_management import BindingManagement
from umbod.core.connectors.sdk.setup.models import SetupField, setup_fields
from umbod.core.connectors.sdk.setup import SetupFailure
from umbod.core.connectors.sdk.setup.inspection import SdkConfigurationSnapshot, SdkSetupSnapshot, inspect_configuration
from umbod.core.persistence import Database
from umbod.proxies import Model

from .sdk_targets import TargetInspection, inspect_targets
from .administrator.envelopes import OperationResult
from .administrator.personal_oauth import OAuthOverview, UnavailableOAuthRead
from .administrator.personal_oauth_operations import PersonalOAuthOperations
from .connector_setup_contracts import DownstreamConfiguration, DownstreamReference, SetupContract, SetupRevision


class InspectNew(SetupContract):
    operation: Literal["inspect_new"] = Field(description="Optionally inspect non-secret creation inputs. Not required before preparation.")
    connector_kind: Literal["downstream_mcp"]


class NewDownstreamSetup(SetupContract):
    connector_kind: Literal["downstream_mcp"]
    prepare_operation: Literal["create"]
    required_fields: tuple[str, ...]
    optional_fields: tuple[str, ...]
    browser_fields: tuple[str, ...]
    authentication_types: tuple[Literal["none", "static_bearer", "oauth"], ...]
    header_types: tuple[StaticTokenHeaderType, ...]
    oauth_modes: tuple[Literal["personal"], ...]


class _DownstreamSetup(SetupContract):
    connector: DownstreamReference
    revision: SetupRevision
    credential_configured: bool
    credential_actions: tuple[CredentialAction, ...]
    header_type: StaticTokenHeaderType | Literal["not_applicable"]


class SharedDownstreamSetup(_DownstreamSetup):
    authentication_type: Literal["none", "static_bearer", "oauth"]
    authorization_mode: Literal["shared"]


class PersonalDownstreamSetup(_DownstreamSetup):
    authentication_type: Literal["oauth"]
    authorization_mode: Literal["personal"]
    personal_oauth: OAuthOverview | UnavailableOAuthRead


type ExistingDownstreamSetup = SharedDownstreamSetup | PersonalDownstreamSetup


class SdkSetup(TargetInspection, SetupContract):
    connector: SdkReference
    active_revision_id: UUID
    published: bool
    configuration_saved: bool
    fields: tuple[SetupField, ...]
    missing_required_settings: tuple[str, ...]


INSPECT_OUTPUT = OperationResult[Literal["inspect_new"], NewDownstreamSetup]


def sdk_setup(connector: SdkReference, snapshot: SdkSetupSnapshot) -> SdkSetup:
    return SdkSetup(
        connector=connector, active_revision_id=snapshot.active_revision_id, published=snapshot.published,
        configuration_saved=snapshot.configuration_saved, fields=setup_fields(snapshot.fields),
        missing_required_settings=tuple(field.name for field in snapshot.fields if field.required and not snapshot.configuration_saved),
        **dict(inspect_targets(snapshot)),
    )


@dataclass(frozen=True)
class ConnectorSetupInspector:
    database: Database

    def inspect_new(self, request: InspectNew) -> NewDownstreamSetup:
        return NewDownstreamSetup(
            connector_kind=request.connector_kind, prepare_operation="create",
            required_fields=(), optional_fields=tuple(DownstreamConfiguration.model_fields),
            browser_fields=("credentials",), authentication_types=("none", "static_bearer", "oauth"),
            header_types=("bearer", "basic", "custom"), oauth_modes=("personal",),
        )

    async def sdk[M: Model](self, identifier: UUID, bindings: BindingManagement[M]) -> SdkConfigurationSnapshot[M]:
        return await inspect_configuration(self.database, identifier, bindings)

    async def existing(
        self, reference: ConnectorReference, personal_oauth: PersonalOAuthOperations,
    ) -> ExistingDownstreamSetup | SetupFailure | Literal["personal_setup_changed"]:
        connector = DownstreamReference.model_validate(dict(reference))
        snapshot = await inspect_downstream_setup(self.database, connector.connector_id)
        if isinstance(snapshot, SetupFailure):
            return snapshot
        definition = snapshot.definition
        if definition.is_personal:
            overview = await personal_oauth.read(definition)
            if await inspect_downstream_setup(self.database, connector.connector_id) != snapshot:
                return "personal_setup_changed"
            return PersonalDownstreamSetup(
                connector=connector, revision=snapshot.revision, credential_configured=snapshot.credential_configured,
                credential_actions=(), authentication_type="oauth", header_type="not_applicable",
                authorization_mode="personal", personal_oauth=overview,
            )
        return SharedDownstreamSetup(
            connector=connector, revision=snapshot.revision, credential_configured=snapshot.credential_configured,
            credential_actions=_credential_actions(definition), authentication_type=definition.auth_type,
            header_type=definition.header_type if isinstance(definition, StaticBearerConnectorDefinition) else "not_applicable",
            authorization_mode="shared",
        )


def _credential_actions(definition: ConnectorDefinition) -> tuple[CredentialAction, ...]:
    if definition.auth_type == "oauth":
        return ("preserve",)
    if definition.auth_type == "none":
        return ("preserve", "replace")
    return ("preserve", "replace", "remove")


NEW_SETUP_GUIDANCE = (
    "Use admin_apply with request.operation prepare_connector_setup and proposal.operation create, "
    "connector.connector_kind downstream_mcp and a fresh UUID proposal.idempotency_key. "
    "Prefill known non-secret optional_fields under configuration or provide {}. "
    "Only authentication with auth_type oauth and authorization_mode personal allows personal_oauth "
    "(requested_scopes and client preferences) and requests advisory discovery for a supplied endpoint_url. "
    "Leave credentials and client IDs for the human in the selected GUI."
)
