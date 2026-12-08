from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken

from umbod.core.callers import AuthenticationProvenance, LegacyGroupClaimPolicy
from umbod.core.callers.groups import resolve_legacy_group_membership
from umbod.core.callers.membership import GroupMembershipResolver
from umbod.core.groups import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.permissions import (
    ConnectorCapabilityPermission,
    InMemoryGroupConnectorToolPermissions,
)
from umbod.core.permissions.domain import ConnectorCapabilityRef, GroupPermissionSet
from umbod.core.permissions.stores.reads import (
    plan_capability_permission_reads,
    plan_connector_permission_reads,
)
from umbod.core.persistence import ReadPlan, ReadSession
from umbod.mcp.auth.agent_tokens import is_agent_access_token, verified_agent_identity
from umbod.mcp.auth.caller import authentication_provenance_for_token
from umbod.mcp.auth.scoped_token import resolve_mcp_groups
from umbod.mcp.auth.membership import capture_mcp_caller, restricted_mcp_grants


class PortableMembershipRules(Protocol):
    async def capture_in_session(
        self, session: ReadSession
    ) -> GroupMembershipResolver: ...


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


class PersistedPortableToolAuthority:
    def __init__(
        self,
        server: FastMCP,
        memberships: PortableMembershipRules,
        claim_fields: Sequence[str],
    ) -> None:
        self._server = server
        self._memberships = memberships
        self._claim_fields = tuple(claim_fields)

    async def allows(
        self, session: ReadSession, token: AccessToken, ref: ConnectorCapabilityRef
    ) -> bool:
        group_ids = await self._group_ids(session, token)
        plan = ReadPlan()
        connectors = plan_connector_permission_reads(plan, group_ids)
        capabilities = plan_capability_permission_reads(plan, group_ids)
        results = await plan.execute(session)
        return any(
            row.connector_id == ref.connector_id
            for handle in connectors
            for row in results.get(handle)
        ) or any(
            (row.connector_id, row.capability_kind, row.capability_key)
            == (ref.connector_id, ref.capability_kind, ref.capability_key)
            for handle in capabilities
            for row in results.get(handle)
        )

    async def _group_ids(
        self, session: ReadSession, token: AccessToken
    ) -> tuple[str, ...]:
        provider = self._server.auth
        if is_agent_access_token(provider, token):
            identity = verified_agent_identity(provider, token)
            if identity is None:
                return ()
            group = GroupInstance(
                group_id=identity.group_id, instance_id=identity.group_instance_id
            )
            current_group = await read_group_instance(session, group.group_id)
            return (group.group_id,) if current_group == group else ()
        provenance = authentication_provenance_for_token(provider, token)
        if provenance is AuthenticationProvenance.UPSTREAM_VERIFIED:
            if self._server.permission_group_claim not in self._claim_fields:
                return ()
            rules = await self._memberships.capture_in_session(session)
            return resolve_mcp_groups(rules, token).group_ids
        if provenance in {
            AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED,
            AuthenticationProvenance.LOCAL_TEST,
        }:
            return resolve_legacy_group_membership(
                token.claims, self._claim_fields, LegacyGroupClaimPolicy.RUNTIME
            ).group_ids
        return ()
