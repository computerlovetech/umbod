from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken

from umbod.core.callers import LegacyGroupClaimPolicy
from umbod.core.permissions.runtime import ConnectorCapabilityPermission, ConnectorGrants
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.mcp.auth.membership import capture_mcp_caller, discovery_capabilities


class CachedSdkAuthority:
    def __init__(
        self, server: FastMCP, permissions: InMemoryGroupConnectorToolPermissions
    ) -> None:
        self._server = server
        self._permissions = permissions

    def capture(self, token: AccessToken) -> ConnectorGrants:
        grants = discovery_capabilities(self._server, token)
        if grants is not None:
            return ConnectorGrants(
                frozenset(),
                frozenset(
                    ConnectorCapabilityPermission(ref.connector_id, ref.capability_kind, ref.capability_key)
                    for ref in grants
                ),
            )
        caller = capture_mcp_caller(
            self._server,
            token,
            self._permissions.group_claim_fields,
            LegacyGroupClaimPolicy.RUNTIME,
        )
        return ConnectorGrants(
            frozenset(),
            frozenset(self._permissions.allowed_capabilities(caller.groups)),
        )
