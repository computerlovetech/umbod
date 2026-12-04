from umbod.core.capabilities.tools.names import PublicToolIdentity
from umbod.core.connectors.downstream_mcp.errors import DiscoveryResultConnectorMismatchError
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


def build_discovery_commit(
    admission: DiscoveryAdmission,
    result: DiscoveryResult,
    native_identities: tuple[PublicToolIdentity, ...],
    failed_catalog: DeleteCatalog | KeepCatalog,
) -> ApplyDiscoveredCatalog:
    connector_id = admission.definition.connector_id
    result_connector_id = result.snapshot.connector_id if isinstance(result, DiscoverySucceeded) else result.connector_id
    if result_connector_id != connector_id:
        raise DiscoveryResultConnectorMismatchError("Discovery result does not match the admitted connector")
    if isinstance(result, DiscoverySucceeded):
        return ApplyDiscoveredCatalog(
            admission=admission,
            native_identities=native_identities,
            connector_id=connector_id,
            catalog=result.snapshot,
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
