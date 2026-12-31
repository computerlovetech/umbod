import json
from dataclasses import dataclass, replace
from hashlib import sha256
from uuid import UUID

from pydantic import ValidationError

from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.group_grants.models import GrantAddition, GrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.group_grants.sources import GrantSources, GrantTargetNotFound, resolve_grant_sources
from umbod.core.group_grants.store import DatabaseGrantReader, DatabaseGrantStore, GrantResourceTooLong
from umbod.core.persistence import Database, DatabaseSession, ReadSession, TransactionMode

from .activation import InvalidFilesystemGrant, filesystem_activation, replace_activation
from .errors import PolicyUnavailable
from .namespaces.models import (
    NamespaceAccessRow,
    NamespaceAssignment,
    NamespaceContribution,
    NamespaceDetails,
    NamespaceLevel,
    NamespacePolicy,
    SharedNamespaceGrant,
    SharedNamespaceResource,
)
from .stores.namespaces import shared_namespace_details


class FilesystemGrantConflict(Exception):
    pass


class _UnboundAssignment(PolicyUnavailable):
    pass


@dataclass(frozen=True, slots=True)
class FilesystemGrantSnapshot:
    target: GrantTarget
    enabled: bool
    node_shares_enabled: bool
    node_share_control: bool
    requires_opt_in: bool
    etag: str
    namespaces: tuple[NamespaceAccessRow, ...]


def _row(
    details: NamespaceDetails, direct: NamespaceLevel, memberships: dict[str, str], enabled: bool,
) -> NamespaceAccessRow:
    policy = details.policy
    inherited = [
        NamespaceContribution(
            group_id=grant.principal.id, instance_id=memberships[grant.principal.id],
            access=grant.access,
        )
        for grant in policy.grants if grant.principal.id in memberships
    ]
    inherited.sort(key=lambda group: (group.group_id, group.instance_id))
    effective = max((direct, *(entry.access for entry in inherited)), key=("none", "read", "read_write").index)
    return NamespaceAccessRow(
        namespace_id=policy.id, root_node_id=policy.root_node_id, name=policy.name,
        description=details.description, direct=direct, inherited=tuple(inherited),
        effective=effective if enabled else "none",
    )


@dataclass(frozen=True, slots=True)
class _NamespaceGrants:
    sources: GrantSources
    issuer: str
    requires_opt_in: bool
    node_share_control: bool
    policies: tuple[NamespacePolicy, ...]
    details: tuple[NamespaceDetails, ...]
    direct: frozenset[SharedNamespaceGrant]

    def rows(self, enabled: bool) -> tuple[NamespaceAccessRow, ...]:
        memberships = {group.group_id: group.instance_id for group in self.sources.groups}
        direct = {grant.resource.namespace_id: grant.action for grant in self.direct}
        return tuple(
            _row(item, direct.get(item.policy.id, "none"), memberships, enabled)
            for item in self.details
        )

    def snapshot(self, enabled: bool, node_shares_enabled: bool) -> FilesystemGrantSnapshot:
        rows = self.rows(enabled)
        evidence = {
            "filesystem_rights_version": 2,
            "target": self.sources.target.model_dump(),
            "issuer": self.issuer,
            "enabled": enabled,
            "node_shares_enabled": node_shares_enabled,
            "node_share_control": self.node_share_control,
            "requires_opt_in": self.requires_opt_in,
            "groups": sorted((group.group_id, group.instance_id) for group in self.sources.groups),
            "namespaces": [row.model_dump(mode="json") for row in rows],
            "revisions": [(item.policy.revision, item.root_revision) for item in self.details],
        }
        canonical = json.dumps(evidence, sort_keys=True, separators=(",", ":"))
        return FilesystemGrantSnapshot(
            target=self.sources.target, enabled=enabled, node_shares_enabled=node_shares_enabled,
            node_share_control=self.node_share_control, requires_opt_in=self.requires_opt_in,
            etag=sha256(canonical.encode()).hexdigest(), namespaces=rows,
        )

    def requested(self, direct: tuple[NamespaceAssignment, ...]) -> frozenset[SharedNamespaceGrant]:
        if not isinstance(direct, tuple):
            raise InvalidFilesystemGrant("Invalid namespace assignments")
        policies = {item.policy.id: item.policy for item in self.details}
        requested: dict[UUID, SharedNamespaceGrant] = {}
        try:
            for entry in direct:
                assignment = NamespaceAssignment.model_validate(entry, strict=True)
                if assignment.namespace_id in requested:
                    raise InvalidFilesystemGrant("Duplicate namespace")
                requested[assignment.namespace_id] = SharedNamespaceGrant(
                    target=self.sources.target, action=assignment.access,
                    resource=SharedNamespaceResource.from_policy(policies[assignment.namespace_id]),
                )
        except (KeyError, ValidationError):
            raise InvalidFilesystemGrant("Invalid namespace assignment") from None
        return frozenset(requested.values())


async def direct_namespace_grants(
    session: ReadSession, sources: GrantSources, issuer: str, *, registry: GrantTargetRegistry,
) -> frozenset[SharedNamespaceGrant]:
    registry.require_recipient(sources.target, "filesystem")
    reader = DatabaseGrantReader(session, "shared_namespace_access", SharedNamespaceGrant, registry=registry)
    direct = await reader.list_for_target(sources.target)
    if len({grant.resource for grant in direct}) != len(direct):
        raise PolicyUnavailable()
    if any(grant.resource.issuer != issuer or grant.target != sources.target for grant in direct):
        raise _UnboundAssignment()
    return frozenset(direct)


async def _load(
    session: ReadSession, sources: GrantSources, issuer: str, *, registry: GrantTargetRegistry,
) -> _NamespaceGrants:
    policy = registry.require_recipient(sources.target, "filesystem")
    policies, details = await shared_namespace_details(session, issuer)
    direct = await direct_namespace_grants(session, sources, issuer, registry=registry)
    if direct:
        roots = {item.policy.id: item.policy.root_node_id for item in details}
        if any(
            roots.get(grant.resource.namespace_id) != grant.resource.root_node_id
            for grant in direct
        ):
            raise _UnboundAssignment()
    return _NamespaceGrants(
        sources=sources, issuer=issuer, requires_opt_in="filesystem" in policy.opt_in,
        node_share_control=policy.node_share_control, policies=policies, details=details, direct=direct,
    )


async def namespace_access_in_session(
    session: ReadSession, sources: GrantSources, issuer: str, *, registry: GrantTargetRegistry,
) -> tuple[tuple[NamespacePolicy, ...], tuple[NamespaceAccessRow, ...]]:
    grants = await _load(session, sources, issuer, registry=registry)
    return grants.policies, grants.rows(enabled=True)


class FilesystemGrantManagementService:
    def __init__(
        self, database: Database, access: AdministratorAccess, issuer: str, *, registry: GrantTargetRegistry,
    ) -> None:
        self._database = database
        self._access = access
        self._issuer = issuer
        self._registry = registry

    async def _current(
        self, session: ReadSession, target: GrantTarget,
    ) -> tuple[_NamespaceGrants, FilesystemGrantSnapshot]:
        self._registry.require_recipient(target, "filesystem")
        sources = await resolve_grant_sources(session, target, registry=self._registry)
        state = await _load(session, sources, self._issuer, registry=self._registry)
        activation = await filesystem_activation(session, target, registry=self._registry)
        return state, state.snapshot(*activation)

    async def read(
        self, principal: AdministratorPrincipal, target: GrantTarget,
    ) -> FilesystemGrantSnapshot:
        self._access.require(principal)
        async with self._database.read_session() as session:
            _, snapshot = await self._current(session, target)
            return snapshot

    async def _apply(
        self, session: DatabaseSession, state: _NamespaceGrants, requested: frozenset[SharedNamespaceGrant],
    ) -> None:
        store = DatabaseGrantStore(session, "shared_namespace_access", SharedNamespaceGrant, registry=self._registry)
        for grant in state.direct - requested:
            if not await store.revoke(grant):
                raise FilesystemGrantConflict()
        additions = tuple(requested - state.direct)
        try:
            if additions and await store.add_many(additions) is GrantAddition.TARGET_NOT_FOUND:
                raise GrantTargetNotFound()
        except GrantResourceTooLong:
            raise PolicyUnavailable() from None

    async def replace(
        self, principal: AdministratorPrincipal, target: GrantTarget, *, expected_etag: str,
        enabled: bool, node_shares_enabled: bool, direct: tuple[NamespaceAssignment, ...],
    ) -> FilesystemGrantSnapshot:
        self._access.require(principal)
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            try:
                state, previous = await self._current(session, target)
            except _UnboundAssignment:
                raise FilesystemGrantConflict() from None
            if previous.etag != expected_etag:
                raise FilesystemGrantConflict()
            requested = state.requested(direct)
            await replace_activation(
                session, target, previous=(previous.enabled, previous.node_shares_enabled),
                enabled=enabled, node_shares_enabled=node_shares_enabled, registry=self._registry,
            )
            await self._apply(session, state, requested)
            return replace(state, direct=requested).snapshot(enabled, node_shares_enabled)
