from umbod.core.capabilities.tools.names import PublicToolIdentitySource, PublicToolNameConflictError
from umbod.core.connectors.downstream_mcp.catalog.discovery_commit import (
    DiscoveryResultConnectorMismatch,
    build_discovery_commit,
)
from umbod.core.connectors.downstream_mcp.discovery_evidence import DiscoveryEvidenceUnavailable
from umbod.core.connectors.downstream_mcp.errors import (
    DownstreamConnectorNotFoundError,
    DownstreamConnectorUnavailableError,
    DiscoveryDefinitionMissingError,
    ObsoleteDownstreamCatalogError,
    PersonalDiscoveryUnavailableError,
)
from umbod.core.connectors.downstream_mcp.management.unit_of_work import KeepCatalog
from umbod.core.connectors.downstream_mcp.models import DiscoveryFailed, DiscoverySucceeded, uses_personal_oauth
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools, DownstreamDiscovery
from umbod.core.diagnostics.discovery import safe_downstream_discovery_reason

from .outcomes import (
    RefreshFailed,
    RefreshFailureDiagnostic,
    RefreshObsolete,
    RefreshObsoleteFailure,
    RefreshOutcome,
    RefreshRejected,
    RefreshSkipped,
    RefreshSkipReason,
    RefreshSucceeded,
)
from .ports import DiscoveryAdmitter, DiscoveryCommitter


class ConnectorRefreshJob:
    def __init__(
        self,
        discovery: DownstreamDiscovery,
        admitter: DiscoveryAdmitter,
        committer: DiscoveryCommitter,
        identity_source: PublicToolIdentitySource,
    ) -> None:
        self._discovery = discovery
        self._admitter = admitter
        self._committer = committer
        self._identity_source = identity_source

    async def refresh_connector(self, connector_id: str) -> RefreshOutcome:
        try:
            admission = await self._admitter.admit_discovery(connector_id)
        except (DownstreamConnectorNotFoundError, DiscoveryDefinitionMissingError):
            return RefreshSkipped(RefreshSkipReason.MISSING_CONNECTOR)
        except PersonalDiscoveryUnavailableError:
            return RefreshSkipped(RefreshSkipReason.PERSONAL_CONNECTOR)
        except DownstreamConnectorUnavailableError:
            return RefreshSkipped(RefreshSkipReason.NO_SHARED_CREDENTIALS)

        if uses_personal_oauth(admission.definition):
            return RefreshSkipped(RefreshSkipReason.PERSONAL_CONNECTOR)

        result = await self._discovery.discover(
            DiscoverDownstreamTools(definition=admission.definition, credential=admission.credential),
        )
        try:
            command = build_discovery_commit(
                admission, result, await self._identity_source.identities(), KeepCatalog(), preserve_activation=False,
            )
            if isinstance(command, DiscoveryResultConnectorMismatch):
                return RefreshRejected(RefreshFailureDiagnostic("connector_mismatch", DiscoveryEvidenceUnavailable()))
            await self._committer.apply_discovery(command)
        except ObsoleteDownstreamCatalogError:
            if isinstance(result, DiscoveryFailed):
                return RefreshObsoleteFailure(_failure_diagnostic(result))
            return RefreshObsolete()
        except PublicToolNameConflictError:
            return RefreshRejected(RefreshFailureDiagnostic("catalog_name_conflict", DiscoveryEvidenceUnavailable()))
        if isinstance(result, DiscoverySucceeded):
            return RefreshSucceeded()
        return RefreshFailed(_failure_diagnostic(result))


def _failure_diagnostic(result: DiscoveryFailed) -> RefreshFailureDiagnostic:
    return RefreshFailureDiagnostic(safe_downstream_discovery_reason(result.reason), result.evidence)
