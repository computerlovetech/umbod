from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import get_access_token

from umbod.core.callers import AuthenticationProvenance, LegacyGroupClaimPolicy
from umbod.core.callers.groups import resolve_legacy_group_membership
from umbod.core.callers.membership import GroupMembershipResolver
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.group_grants.authorization import InvalidManagedCredential
from umbod.core.permissions.authority import (
    ConnectorGrantEvidence,
    ConnectorGrantSnapshot,
    connector_snapshot_for_caller,
    connector_snapshot_in_session,
    read_group_capability_rows,
)
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.persistence import Database, ReadSession
from umbod.core.system_settings.provider_exposure import read_exposure_state
from umbod.core.system_settings.target_exposure import NO_TARGET_EXPOSURE, TargetExposure
from umbod.core.tool_exposure import ExposureMode, resolve_exposure
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, verified_managed_credential
from umbod.mcp.auth.caller import authentication_provenance_for_token, caller_context_from_access_token
from umbod.mcp.auth.group_scope import AllMcpGroups
from umbod.mcp.auth.membership import connector_mcp_grants, verified_mcp_caller
from umbod.mcp.auth.scoped_token import mcp_group_scope, resolve_mcp_groups
from umbod.mcp.connector_scope import current_request_connector_scope
from umbod.mcp.connectors.invocation_route import invocation_route


class CapabilityMembershipRules(Protocol):
    async def capture_in_session(
        self, session: ReadSession
    ) -> GroupMembershipResolver: ...


@dataclass(frozen=True, slots=True)
class ExactCapabilityGrants:
    groups: frozenset[str]
    grant_ids: frozenset[str]
    target_exposure: TargetExposure = field(default=NO_TARGET_EXPOSURE, compare=False)

    async def exposure_mode(
        self, session: ReadSession, connector_id: str, default_mode: ExposureMode, *, direct_only: bool,
    ) -> ExposureMode:
        key = f"connector:{connector_id}"
        exposure = await read_exposure_state(session, key, default_mode)
        return resolve_exposure(
            exposure.policy, self.groups, direct_only=direct_only, override=self.target_exposure.active(key),
        ).mode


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

    async def allows_downstream(
        self, session: ReadSession, token: AccessToken, ref: ConnectorCapabilityRef, *,
        default_mode: ExposureMode,
    ) -> bool:
        scope = current_request_connector_scope()
        if scope and scope != ref.connector_id:
            return False
        grants = await self.exact_grants(session, token, ref)
        if grants is None:
            return False
        if ref.capability_kind != "tool" or connector_mcp_grants(self._server, token) is None:
            return True
        mode = await grants.exposure_mode(session, ref.connector_id, default_mode, direct_only=False)
        return invocation_route.get() == mode and isinstance(connector_mcp_grants(self._server, token), ConnectorGrantSnapshot)

    async def exact_grants(
        self, session: ReadSession, token: AccessToken, ref: ConnectorCapabilityRef,
    ) -> ExactCapabilityGrants | None:
        captured = connector_mcp_grants(self._server, token)
        if captured is None:
            group_ids = await self._group_ids(session, token)
            grants = await _group_grants(session, group_ids, ref)
            return grants if grants.groups else None
        if not isinstance(captured, ConnectorGrantSnapshot) or ref not in captured.capabilities:
            return None
        current = await self._refresh(session, token, captured)
        if (
            current is None or current.target != captured.target
            or current.memberships != captured.memberships
            or current.revision != captured.revision
            or _sources(current, ref) != _sources(captured, ref)
            or connector_mcp_grants(self._server, token) is not captured
        ):
            return None
        grants = ExactCapabilityGrants(
            current.granting_groups(ref), current.grant_ids(ref), current.target_exposure,
        )
        return grants if grants.grant_ids else None

    async def _refresh(
        self, session: ReadSession, token: AccessToken, captured: ConnectorGrantSnapshot,
    ) -> ConnectorGrantSnapshot | None:
        provider = self._server.auth
        caller = verified_mcp_caller(self._server, token)
        if caller is not None:
            provenance = authentication_provenance_for_token(provider, token)
            if (
                not isinstance(mcp_group_scope(token), AllMcpGroups)
                or caller_context_from_access_token(token, provenance) != caller.caller
                or self._server.permission_group_claim not in self._claim_fields
            ):
                return None
            rules = await self._memberships.capture_in_session(session)
            refreshed = caller.model_copy(update={"groups": resolve_mcp_groups(rules, token)})
            registry = self._server.caller_snapshot_middleware.registry
            return await connector_snapshot_for_caller(session, refreshed, registry=registry)
        if not isinstance(provider, PublicManagedMultiAuth):
            return None
        credential = verified_managed_credential(provider, token)
        if credential is None or credential.target != captured.target:
            return None
        try:
            _, current = await connector_snapshot_in_session(session, credential, registry=provider.registry)
        except InvalidManagedCredential:
            return None
        return current

    async def _group_ids(
        self, session: ReadSession, token: AccessToken
    ) -> tuple[str, ...]:
        provider = self._server.auth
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


async def _group_grants(
    session: ReadSession, group_ids: tuple[str, ...], ref: ConnectorCapabilityRef,
) -> ExactCapabilityGrants:
    matches = tuple(
        row
        for row in await read_group_capability_rows(session, group_ids)
        if (row.connector_id, row.capability_kind, row.capability_key)
        == (ref.connector_id, ref.capability_kind, ref.capability_key)
    )
    return ExactCapabilityGrants(
        frozenset(row.target_id for row in matches), frozenset(row.grant_id for row in matches)
    )


def _sources(snapshot: ConnectorGrantSnapshot, ref: ConnectorCapabilityRef) -> frozenset[ConnectorGrantEvidence]:
    return frozenset(item for item in snapshot.evidence if item.ref == ref)


class PersistedCapabilityPermissions:
    def __init__(
        self, database: Database, authority: PersistedCapabilityAuthority, *, default_mode: ExposureMode,
    ) -> None:
        self._default_mode = default_mode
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
                return await self._authority.allows_downstream(
                    session, token, ref, default_mode=self._default_mode,
                )
        except Exception:
            return False
