from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken

from umbod.core.callers import LegacyGroupClaimPolicy
from umbod.core.permissions.runtime import ConnectorGrants
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.mcp.auth.membership import capture_mcp_caller, restricted_mcp_grants


class CachedPortableToolAuthority:
    def __init__(
        self, server: FastMCP, permissions: InMemoryGroupConnectorToolPermissions
    ) -> None:
        self._server = server
        self._permissions = permissions

    def capture(self, token: AccessToken) -> ConnectorGrants:
        grants = restricted_mcp_grants(self._server, token)
        if grants is not None:
            return ConnectorGrants.from_groups((grants,))
        caller = capture_mcp_caller(
            self._server,
            token,
            self._permissions.group_claim_fields,
            LegacyGroupClaimPolicy.RUNTIME,
        )
        return ConnectorGrants(
            frozenset(
                self._permissions.explicitly_granted_connector_ids(caller.groups)
            ),
            frozenset(self._permissions.allowed_capabilities(caller.groups)),
        )
