from collections.abc import Sequence
from typing import Protocol

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import get_access_token

from umbod.core.capabilities import CapabilityIdentity

from umbod.core.callers import AuthenticationProvenance, LegacyGroupClaimPolicy
from umbod.core.callers.groups import resolve_legacy_group_membership
from umbod.core.callers.membership import GroupMembershipResolver
from umbod.core.groups import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.stores.reads import (
    plan_capability_permission_reads,
    plan_connector_permission_reads,
)
from umbod.core.persistence import Database, ReadPlan, ReadSession
from umbod.mcp.auth.agent_tokens import is_agent_access_token, verified_agent_identity
from umbod.mcp.auth.caller import authentication_provenance_for_token
from umbod.mcp.auth.scoped_token import resolve_mcp_groups


class CapabilityMembershipRules(Protocol):
    async def capture_in_session(
        self, session: ReadSession
    ) -> GroupMembershipResolver: ...


class PersistedCapabilityAuthority:
    def __init__(
        self,
        server: FastMCP,
        memberships: CapabilityMembershipRules,
        claim_fields: Sequence[str],
    ) -> None:
        self._server = server
        self._memberships = memberships
        self._claim_fields = tuple(claim_fields)

    async def allows(
        self, session: ReadSession, token: AccessToken, ref: ConnectorCapabilityRef,
        *, allow_connector_grant: bool,
    ) -> bool:
        group_ids = await self._group_ids(session, token)
        if not group_ids:
            return False
        plan = ReadPlan()
        connectors = plan_connector_permission_reads(plan, group_ids) if allow_connector_grant else ()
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


class PersistedCapabilityPermissions:
    def __init__(self, database: Database, authority: PersistedCapabilityAuthority) -> None:
        self._database = database
        self._authority = authority

    async def allows(self, identity: CapabilityIdentity) -> bool:
        token = get_access_token()
        if token is None:
            return False
        ref = ConnectorCapabilityRef(
            identity.connector_id, identity.capability_kind, identity.capability_key
        )
        try:
            async with self._database.read_session() as session:
                return await self._authority.allows(
                    session, token, ref, allow_connector_grant=False
                )
        except Exception:
            return False
