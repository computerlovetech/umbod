from umbod.core.capabilities.tools.names import PublicToolIdentity
from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    ApplyDiscoveredCatalog,
    DeleteCatalog,
    KeepCatalog,
)
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorHealthy,
    ConnectorUnhealthy,
    DiscoveryAdmission,
    DiscoveryResult,
    DiscoverySucceeded,
)


class DiscoveryResultConnectorMismatch:
    __slots__ = ()


def build_discovery_commit(
    admission: DiscoveryAdmission,
    result: DiscoveryResult,
    native_identities: tuple[PublicToolIdentity, ...],
    failed_catalog: DeleteCatalog | KeepCatalog,
    *,
    preserve_activation: bool,
) -> ApplyDiscoveredCatalog | DiscoveryResultConnectorMismatch:
    connector_id = admission.definition.connector_id
    result_connector_id = result.snapshot.connector_id if isinstance(result, DiscoverySucceeded) else result.connector_id
    if result_connector_id != connector_id:
        return DiscoveryResultConnectorMismatch()
    if isinstance(result, DiscoverySucceeded):
        return ApplyDiscoveredCatalog(
            admission=admission,
            native_identities=native_identities,
            connector_id=connector_id,
            catalog=result.snapshot,
            preserve_activation=preserve_activation,
            health=ConnectorHealthy(connector_id=connector_id, checked_at=result.snapshot.discovered_at),
            operation_names=tuple(tool.identity.downstream_name for tool in result.snapshot.tools),
        )
    return ApplyDiscoveredCatalog(
        admission=admission,
        native_identities=native_identities,
        connector_id=connector_id,
        catalog=failed_catalog,
        health=ConnectorUnhealthy(connector_id=connector_id, checked_at=result.attempted_at, reason=result.reason),
        operation_names=(),
    )
