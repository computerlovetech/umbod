from dataclasses import dataclass

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken

from umbod.core.callers import LegacyGroupClaimPolicy
from umbod.core.permissions import (
    ConnectorCapabilityPermission,
    InMemoryGroupConnectorToolPermissions,
)
from umbod.core.permissions.domain import GroupPermissionSet
from umbod.mcp.auth.membership import capture_mcp_caller, restricted_mcp_grants


@dataclass(frozen=True, slots=True)
class PortableToolGrants:
    connector_ids: frozenset[str]
    capabilities: frozenset[ConnectorCapabilityPermission]

    def allows(self, connector_id: str, operation: str) -> bool:
        return (
            connector_id in self.connector_ids
            or ConnectorCapabilityPermission(connector_id, "tool", operation)
            in self.capabilities
        )


class CachedPortableToolAuthority:
    def __init__(
        self, server: FastMCP, permissions: InMemoryGroupConnectorToolPermissions
    ) -> None:
        self._server = server
        self._permissions = permissions

    def capture(self, token: AccessToken) -> PortableToolGrants:
        grants = restricted_mcp_grants(self._server, token)
        if grants is not None:
            return _restricted_grants(grants)
        caller = capture_mcp_caller(
            self._server,
            token,
            self._permissions.group_claim_fields,
            LegacyGroupClaimPolicy.RUNTIME,
        )
        return PortableToolGrants(
            frozenset(
                self._permissions.explicitly_granted_connector_ids(caller.groups)
            ),
            frozenset(self._permissions.allowed_capabilities(caller.groups)),
        )


def _restricted_grants(grants: GroupPermissionSet) -> PortableToolGrants:
    return PortableToolGrants(
        frozenset(grants.connector_ids),
        frozenset(
            ConnectorCapabilityPermission(
                ref.connector_id, ref.capability_kind, ref.capability_key
            )
            for ref in grants.capabilities
        ),
    )
