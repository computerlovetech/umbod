from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.capabilities.tools.names import PublicToolNameConflictError
from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.connectors.downstream_mcp.management.queries import Readiness
from umbod.core.connectors.downstream_mcp.catalog import DownstreamConnectorCatalogLifecycle
from umbod.core.connectors.downstream_mcp.endpoint_access import (
    AnonymousInitializationResult, CheckMcpEndpointAccess, McpEndpointAccessCheck,
)
from umbod.core.connectors.downstream_mcp.errors import (
    DiscoveryDefinitionMissingError, DownstreamConnectorNotFoundError, DownstreamConnectorUnavailableError,
    DownstreamCredentialMissingError, ObsoleteDownstreamCatalogError, PersonalDiscoveryUnavailableError,
)
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorQueries
from umbod.core.connectors.downstream_mcp.management.unit_of_work import DiscoveryActivationConflict
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition, DiscoveryFailed, DiscoveryResult, DomainModel,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationUnavailable
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import (
    PersonalOAuthSetupStore,
)
from umbod.core.connectors.downstream_mcp.stores import (
    ConnectorHealthFound,
)
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.responses import RetryAdvice
from umbod.mcp.connector_setup_contracts import DownstreamReference
from umbod.mcp.responses.progress import operation_completed, operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected

_READ_ERRORS = (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, ValidationError)


class OAuthEvidence(DomainModel):
    kind: Literal["oauth_discovered", "oauth_not_confirmed", "oauth_not_checked"]


class ConnectivityStatus(DomainModel):
    connector: DownstreamReference
    anonymous_initialization: AnonymousInitializationResult
    oauth: OAuthEvidence


class UnknownHealth(DomainModel):
    status: Literal["unknown"]


class DiscoveryHealth(DomainModel):
    status: Literal["healthy", "unhealthy"]
    checked_at: datetime


class AuthenticationStatus(DomainModel):
    connector: DownstreamReference
    auth_type: Literal["none", "static_bearer", "oauth"]
    authorization_mode: Literal["shared", "personal"]
    status: Readiness
    health: Annotated[UnknownHealth | DiscoveryHealth, Field(discriminator="status")]


class DiscoverySummary(DomainModel):
    connector: DownstreamReference
    discovered_at: datetime
    tools: int
    prompts: int
    resources: int
    resource_templates: int


def _not_started(code: str, message: str) -> BuiltinToolRejected:
    operation_rejected_before_work()
    return operation_rejected(code, message, RetryAdvice.AFTER_CORRECTION)


def _unavailable() -> BuiltinToolRejected:
    return _not_started(
        "downstream_connector_unavailable", "Select a current downstream MCP connector with list_connectors.",
    )


def _discovery_failed() -> BuiltinToolRejected:
    return operation_rejected(
        "downstream_discovery_failed",
        "Inspect connector configuration, authentication and connectivity before retrying discovery.",
        RetryAdvice.INSPECT_BEFORE_RETRY,
    )


@dataclass(frozen=True)
class DownstreamOperations:
    access: AdministratorAccess
    queries: DownstreamConnectorQueries
    personal_setup: PersonalOAuthSetupStore
    redirect_uri: str
    open_check: Callable[[], AbstractAsyncContextManager[McpEndpointAccessCheck]]
    lifecycle: DownstreamConnectorCatalogLifecycle

    async def _definition(self, principal: AdministratorPrincipal, connector: DownstreamReference) -> ConnectorDefinition:
        self.access.require(principal)
        try:
            return await self.queries.get(connector.connector_id)
        except (DownstreamConnectorNotFoundError, *_READ_ERRORS):
            error = _unavailable()
        raise error

    async def connectivity(self, principal: AdministratorPrincipal, connector: DownstreamReference) -> ConnectivityStatus:
        definition = await self._definition(principal, connector)
        try:
            command = CheckMcpEndpointAccess(endpoint_url=definition.endpoint_url)
        except ValidationError:
            failure = _not_started(
                "downstream_endpoint_unsupported", "Review the saved endpoint in Umbod. Anonymous checks require a supported HTTPS endpoint.",
            )
        else:
            return await self._probe(connector, command)
        raise failure

    async def _probe(self, connector: DownstreamReference, command: CheckMcpEndpointAccess) -> ConnectivityStatus:
        try:
            async with self.open_check() as check:
                result = await check.check(command)
        except Exception:
            failure = operation_rejected(
                "downstream_connectivity_unavailable", "Review the saved endpoint and network policy before retrying the anonymous check.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            )
        else:
            return ConnectivityStatus(
                connector=connector, anonymous_initialization=result.anonymous_initialization,
                oauth=OAuthEvidence(kind=result.oauth.kind),
            )
        raise failure

    async def authentication(self, principal: AdministratorPrincipal, connector: DownstreamReference) -> AuthenticationStatus:
        definition = await self._definition(principal, connector)
        try:
            status = await self.queries.authentication_readiness(definition, self.personal_setup, self.redirect_uri)
        except (ConnectorConfigurationDecryptionError, PersonalOAuthConfigurationUnavailable, *_READ_ERRORS):
            status = "unknown"
        return AuthenticationStatus(
            connector=connector, auth_type=definition.auth_type,
            authorization_mode="personal" if definition.is_personal else "shared",
            status=status, health=await self._health(definition),
        )

    async def _health(self, definition: ConnectorDefinition) -> UnknownHealth | DiscoveryHealth:
        unknown = UnknownHealth(status="unknown")
        if definition.is_personal:
            return unknown
        try:
            result = await self.queries.health(definition.connector_id)
        except (DownstreamConnectorNotFoundError, *_READ_ERRORS):
            return unknown
        if isinstance(result, ConnectorHealthFound):
            return DiscoveryHealth(status=result.health.status, checked_at=result.health.checked_at)
        return unknown

    async def refresh(self, principal: AdministratorPrincipal, connector: DownstreamReference) -> DiscoverySummary:
        self.access.require(principal)
        result = await self._refresh(connector.connector_id)
        if isinstance(result, BuiltinToolRejected):
            raise result
        operation_completed()
        if isinstance(result, DiscoveryFailed):
            raise _discovery_failed()
        snapshot = result.snapshot
        return DiscoverySummary(
            connector=connector, discovered_at=snapshot.discovered_at, tools=len(snapshot.tools),
            prompts=len(snapshot.prompts), resources=len(snapshot.resources), resource_templates=len(snapshot.resource_templates),
        )

    async def _refresh(self, connector_id: str) -> DiscoveryResult | BuiltinToolRejected:
        try:
            return await self.lifecycle.refresh_preserving_activation(connector_id)
        except (DownstreamConnectorNotFoundError, DiscoveryDefinitionMissingError):
            return _unavailable()
        except PersonalDiscoveryUnavailableError:
            return _not_started(
                "personal_discovery_required", "Shared discovery is unavailable for personal connectors. Use read_personal_tools to review administrator policy.",
            )
        except DiscoveryActivationConflict:
            return operation_rejected(
                "downstream_activation_conflict", "Refresh would remove saved activation choices. Inspect configuration and review the upstream catalog before retrying.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            )
        except (ObsoleteDownstreamCatalogError, PublicToolNameConflictError):
            return operation_rejected(
                "downstream_discovery_conflict", "Inspect current configuration and published tool names before retrying discovery.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            )
        except (DownstreamCredentialMissingError, DownstreamConnectorUnavailableError):
            return _not_started(
                "downstream_credentials_required", "Inspect authentication status and complete credential setup in Umbod before retrying.",
            )
        except Exception:
            return _discovery_failed()
