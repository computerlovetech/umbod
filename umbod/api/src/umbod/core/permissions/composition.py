from umbod.core.activation.domain import CapabilityActivationReader
from umbod.core.capabilities import (
    CapabilityCatalog,
    CatalogCapabilityReadiness,
    ConnectorStoreCapabilityActivation,
    ConnectorStoreCapabilityPublication,
)
from umbod.core.connectors.downstream_mcp.permissions import PersonalDownstreamPermissionCatalog
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionReader
from umbod.core.connectors.sdk.managed.ports import ManagedPermissionTargetReader
from umbod.core.permissions.catalog import (
    CapabilityPermissionCatalog,
    CompositeConnectorToolPermissionCatalog,
)
from umbod.core.permissions.sdk import SdkPermissionCatalog
from umbod.core.permissions.ports import AssignablePermissionCatalog
from umbod.core.publishing import ConnectorPublicationReader


def compose_connector_permission_catalog(
    downstream: CapabilityCatalog,
    definitions: ConnectorDefinitionReader,
    publishing: ConnectorPublicationReader,
    activations: CapabilityActivationReader,
    sdk_targets: ManagedPermissionTargetReader,
) -> AssignablePermissionCatalog:
    return CompositeConnectorToolPermissionCatalog((
        _downstream_permission_catalog(downstream, definitions, publishing, activations),
        SdkPermissionCatalog(sdk_targets),
    ))


def _downstream_permission_catalog(
    capabilities: CapabilityCatalog,
    definitions: ConnectorDefinitionReader,
    publishing: ConnectorPublicationReader,
    activations: CapabilityActivationReader,
) -> AssignablePermissionCatalog:
    catalog = CapabilityPermissionCatalog(
        capabilities,
        "downstream_mcp",
        ConnectorStoreCapabilityPublication("downstream_mcp", publishing),
        ConnectorStoreCapabilityActivation("downstream_mcp", activations),
        CatalogCapabilityReadiness(capabilities),
    )
    return PersonalDownstreamPermissionCatalog(catalog, definitions, publishing)
