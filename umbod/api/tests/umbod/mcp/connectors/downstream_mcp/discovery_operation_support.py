from datetime import UTC, datetime
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.connectors.downstream_mcp.management import no_downstream_connector_mutation_fault, utc_clock
from umbod.core.connectors.downstream_mcp.stores.personal.tools.policies import PersonalToolPolicyStoreService
from umbod.core.persistence import Database
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions

from umbod.core.connectors.downstream_mcp.personal.connections.caller import UnavailablePersonalCaller
from umbod.core.connectors.downstream_mcp.personal.tools.models import PersonalToolDiscoveryQuery, PersonalToolRecord
from umbod.mcp.connectors.downstream_mcp.permissions import DownstreamToolPermissionPolicySource, UnrestrictedDownstreamToolPermissionPolicy
from umbod.mcp.connectors.downstream_mcp.personal_discovery import PersonalDiscoveryOperations
from umbod.mcp.connectors.downstream_mcp.runtime import DownstreamDiscoveryRuntime


def personal_policies(database: Database) -> PersonalToolPolicyStoreService:
    return PersonalToolPolicyStoreService(database, utc_clock, no_downstream_connector_mutation_fault)


class CapturedCapabilityPermissions:
    def __init__(self, source: DownstreamToolPermissionPolicySource) -> None:
        self._source = source

    async def allows(self, identity: CapabilityIdentity) -> bool:
        return self._source.capture().allows_capability(
            identity.connector_id, identity.capability_kind, identity.capability_key
        )


class UnavailableCallers:
    async def get_caller(self) -> UnavailablePersonalCaller:
        return UnavailablePersonalCaller(kind="unavailable")


class RejectingDiscoveryReader:
    async def read_available(self, query: PersonalToolDiscoveryQuery) -> tuple[PersonalToolRecord, ...]:
        raise AssertionError("MCP discovery must not filter by execution readiness")

    async def read_discoverable(self, query: PersonalToolDiscoveryQuery) -> tuple[PersonalToolRecord, ...]:
        raise AssertionError("Private readiness must not be read")


def empty_personal_discovery(runtime: DownstreamDiscoveryRuntime) -> PersonalDiscoveryOperations:
    return personal_discovery_with_policy(runtime, UnrestrictedDownstreamToolPermissionPolicy())


def personal_discovery_with_policy(runtime: DownstreamDiscoveryRuntime, permission_policy: DownstreamToolPermissionPolicySource) -> PersonalDiscoveryOperations:
    return PersonalDiscoveryOperations(runtime, UnavailableCallers(), RejectingDiscoveryReader(), InMemoryGroupConnectorToolPermissions(group_claim_fields=()), lambda: datetime.now(UTC), permission_policy)
