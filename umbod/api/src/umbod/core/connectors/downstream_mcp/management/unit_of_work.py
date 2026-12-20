from typing import Callable, Literal, Protocol, TypedDict
from uuid import UUID

from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.capabilities.tools.names import PublicToolIdentity
from umbod.core.invocation.tools.configuration_read import ConnectorActivationReader
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorConflictError, DownstreamConnectorUnavailableError
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthSettings
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    DiscoveryAdmission,
    ConnectorHealth,
    CredentialState,
    DomainModel,
    RegistrationSource,
    ToolCatalogSnapshot,
    uses_personal_oauth,
)


class KeepCredential(DomainModel):
    action: Literal["keep"] = "keep"


class ReplaceCredential(DomainModel):
    action: Literal["replace"] = "replace"
    credential: CredentialState


class DeleteCredential(DomainModel):
    action: Literal["delete"] = "delete"


CredentialMutation = KeepCredential | ReplaceCredential | DeleteCredential


class KeepCatalog(DomainModel):
    action: Literal["keep"] = "keep"


class ReplaceCatalog(DomainModel):
    action: Literal["replace"] = "replace"
    snapshot: ToolCatalogSnapshot


class DeleteCatalog(DomainModel):
    action: Literal["delete"] = "delete"


CatalogMutation = KeepCatalog | ReplaceCatalog | DeleteCatalog


class KeepHealth(DomainModel):
    action: Literal["keep"] = "keep"


class ReplaceHealth(DomainModel):
    action: Literal["replace"] = "replace"
    health: ConnectorHealth


class DeleteHealth(DomainModel):
    action: Literal["delete"] = "delete"


HealthMutation = KeepHealth | ReplaceHealth | DeleteHealth


class PreserveActivation(DomainModel):
    action: Literal["preserve"] = "preserve"


class ReconcileActivation(DomainModel):
    action: Literal["reconcile"] = "reconcile"
    operation_names: tuple[str, ...]


ActivationMutation = PreserveActivation | ReconcileActivation


class PreservePublication(DomainModel):
    action: Literal["preserve"] = "preserve"


class UnpublishConnector(DomainModel):
    action: Literal["unpublish"] = "unpublish"


class DeletePublication(DomainModel):
    action: Literal["delete"] = "delete"


PublicationMutation = PreservePublication | UnpublishConnector | DeletePublication


class CreateDownstreamConnectorAggregate(DomainModel):
    registration_source: RegistrationSource = "standalone"
    definition: ConnectorDefinition
    credential: ReplaceCredential | DeleteCredential
    catalog: ReplaceCatalog | DeleteCatalog
    health: ReplaceHealth | DeleteHealth
    activation: ReconcileActivation
    publication: PreservePublication | DeletePublication


class CreatePersonalOAuthConnectorAggregate(DomainModel):
    aggregate: CreateDownstreamConnectorAggregate
    configuration: PersonalOAuthSettings


class ReplaceDownstreamConnectorAggregate(DomainModel):
    setup_id: RegistrationSource = "standalone"
    review_version: int = 0
    native_identities: tuple[PublicToolIdentity, ...]
    definition: ConnectorDefinition
    credential: CredentialMutation
    catalog: CatalogMutation
    health: HealthMutation
    activation: ActivationMutation
    publication: PublicationMutation
    expected_generation: int

    def require_current(self, generation: int) -> None:
        if generation != self.expected_generation:
            raise DownstreamConnectorConflictError(self.definition.connector_id)


class PublishDownstreamConnectorAggregate(DomainModel):
    connector_id: str
    native_identities: tuple[PublicToolIdentity, ...]
    personal_oauth_redirect_uri: str = ""

    def require_capabilities(self, snapshot: ToolCatalogSnapshot) -> None:
        if not any((snapshot.tools, snapshot.prompts, snapshot.resources, snapshot.resource_templates)):
            raise DownstreamConnectorUnavailableError(self.connector_id)


class ConnectorMetadataChanges(TypedDict, total=False):
    display_name: str
    tool_name_prefix: str
    capability_description: str
    public_path: str


class UpdateDownstreamConnectorMetadata(DomainModel):
    connector_id: str
    changes: ConnectorMetadataChanges
    native_identities: tuple[PublicToolIdentity, ...]

    def apply(self, current: ConnectorDefinition) -> ConnectorDefinition:
        if uses_personal_oauth(current):
            raise ValueError("Personal OAuth configuration is not supported yet")
        return current.model_copy(update=self.changes)


class DeleteDownstreamConnectorAggregate(DomainModel):
    connector_id: str


class InvalidateDownstreamConnectorAggregate(DomainModel):
    connector_id: str
    health: ConnectorHealth


class DiscoveryActivationConflict(DownstreamConnectorConflictError):
    pass


class ApplyDiscoveredCatalog(DomainModel):
    admission: DiscoveryAdmission
    native_identities: tuple[PublicToolIdentity, ...]
    connector_id: str
    catalog: ToolCatalogSnapshot | DeleteCatalog | KeepCatalog
    health: ConnectorHealth
    operation_names: tuple[str, ...]
    preserve_activation: bool = False

    def activation_keys(self) -> tuple[tuple[CapabilityKind, tuple[str, ...]], ...]:
        if not isinstance(self.catalog, ToolCatalogSnapshot):
            return ()
        return (
            ("tool", self.operation_names),
            ("prompt", tuple(prompt.name for prompt in self.catalog.prompts)),
            ("resource", tuple(resource.uri for resource in self.catalog.resources)),
            ("resource_template", tuple(template.uri_template for template in self.catalog.resource_templates)),
        )

    async def require_retained_activation(self, reader: ConnectorActivationReader) -> None:
        for kind, keys in self.activation_keys():
            saved = await reader.get_connector_statuses("downstream_mcp", self.connector_id, kind)
            if saved.keys() - keys:
                raise DiscoveryActivationConflict(self.connector_id)


class DownstreamConnectorUnitOfWork(Protocol):
    async def configuration_generation(self, connector_id: str) -> int: ...

    async def setup_generation(
        self, setup_id: UUID, definition: ConnectorDefinition, credential_replaced: bool, review_version: int,
    ) -> int: ...

    async def admit_discovery(self, connector_id: str) -> DiscoveryAdmission: ...

    async def create(self, command: CreateDownstreamConnectorAggregate) -> None: ...

    async def create_personal_oauth(self, command: CreatePersonalOAuthConnectorAggregate) -> None: ...

    async def replace(self, command: ReplaceDownstreamConnectorAggregate) -> None: ...

    async def check_publication(self, command: PublishDownstreamConnectorAggregate) -> None: ...

    async def publish(self, command: PublishDownstreamConnectorAggregate) -> bool: ...

    async def update_metadata(self, command: UpdateDownstreamConnectorMetadata) -> ConnectorDefinition: ...

    async def delete(self, command: DeleteDownstreamConnectorAggregate) -> None: ...

    async def invalidate(self, command: InvalidateDownstreamConnectorAggregate) -> None: ...

    async def apply_discovery(self, command: ApplyDiscoveredCatalog) -> None: ...


DownstreamConnectorMutationFault = Callable[[str], None]


def no_downstream_connector_mutation_fault(phase: str) -> None:
    del phase
    return None
