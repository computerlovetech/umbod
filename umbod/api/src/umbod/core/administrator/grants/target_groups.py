from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from pydantic import Field

from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.filesystem.group_grants import FilesystemGrantAction, FilesystemNodeResource
from umbod.core.filesystem.namespaces.models import NamespaceDetails, NamespaceLevel, NamespaceModel
from umbod.core.filesystem.stores.group_grants import list_group_node_grants
from umbod.core.filesystem.stores.namespaces import shared_namespace_details
from umbod.core.group_grants.models import GrantName, GrantTarget
from umbod.core.group_grants.registry import GrantTargetNotFound, GrantTargetRegistry
from umbod.core.group_grants.sources import resolve_grant_sources
from umbod.core.groups.models import GroupInstance
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.stores.grant_reader import read_group_permissions
from umbod.core.persistence import Database, ReadSession
from umbod.core.skills.grant_catalogue import SkillGrantCatalogue
from umbod.core.skills.grant_catalogue_store import read_group_skill_catalogue

from .assignments import GroupGrantAssignment


@dataclass(frozen=True, slots=True)
class GroupConnectorSnapshot:
    group: GroupInstance
    connectors: tuple[str, ...]
    direct: tuple[ConnectorCapabilityRef, ...]


class GroupNamespaceRow(NamespaceModel):
    namespace_id: UUID
    root_node_id: UUID
    name: str
    description: str
    direct: NamespaceLevel
    revision: int = Field(ge=1)


@dataclass(frozen=True, slots=True)
class GroupFilesystemSnapshot:
    group: GroupInstance
    namespaces: tuple[GroupNamespaceRow, ...]
    nodes: tuple[GroupGrantAssignment[FilesystemNodeResource, FilesystemGrantAction], ...]


def _namespace_row(details: NamespaceDetails, group_id: str) -> GroupNamespaceRow:
    policy = details.policy
    return GroupNamespaceRow(
        namespace_id=policy.id,
        root_node_id=policy.root_node_id,
        name=policy.name,
        description=details.description,
        direct=next((grant.access for grant in policy.grants if grant.principal.id == group_id), "none"),
        revision=policy.revision,
    )


async def resolve_group(
    session: ReadSession, target: GrantTarget, domain: GrantName, *, registry: GrantTargetRegistry,
) -> GroupInstance:
    if registry.require(target, domain).administration != "group_instance":
        raise GrantTargetNotFound
    sources = await resolve_grant_sources(session, target, registry=registry)
    if sources.direct_group is None:
        raise GrantTargetNotFound
    return sources.direct_group


class GroupTargetService:
    def __init__(
        self, database: Database, access: AdministratorAccess, issuer: str, *, registry: GrantTargetRegistry,
    ) -> None:
        self._database = database
        self._access = access
        self._issuer = issuer
        self._registry = registry

    @asynccontextmanager
    async def _read(
        self, principal: AdministratorPrincipal, target: GrantTarget, domain: GrantName,
    ) -> AsyncIterator[tuple[ReadSession, GroupInstance]]:
        self._access.require(principal)
        async with self._database.read_session() as session:
            yield session, await resolve_group(session, target, domain, registry=self._registry)

    async def resolve(
        self, principal: AdministratorPrincipal, target: GrantTarget, domain: GrantName,
    ) -> GroupInstance:
        async with self._read(principal, target, domain) as (_, group):
            return group

    async def connectors(
        self, principal: AdministratorPrincipal, target: GrantTarget,
    ) -> GroupConnectorSnapshot:
        async with self._read(principal, target, "connectors") as (session, group):
            permissions = await read_group_permissions(session, group.group_id)
            return GroupConnectorSnapshot(group, permissions.connector_ids, permissions.capabilities)

    async def skills(
        self, principal: AdministratorPrincipal, target: GrantTarget,
    ) -> SkillGrantCatalogue:
        async with self._read(principal, target, "skills") as (session, group):
            return await read_group_skill_catalogue(session, group, registry=self._registry)

    async def filesystem(
        self, principal: AdministratorPrincipal, target: GrantTarget,
    ) -> GroupFilesystemSnapshot:
        async with self._read(principal, target, "filesystem") as (session, group):
            _, details = await shared_namespace_details(session, self._issuer)
            grants = await list_group_node_grants(session, group)
            return GroupFilesystemSnapshot(
                group=group,
                namespaces=tuple(_namespace_row(item, group.group_id) for item in details),
                nodes=tuple(
                    GroupGrantAssignment[FilesystemNodeResource, FilesystemGrantAction](
                        resource=grant.resource, action=grant.action,
                    )
                    for grant in grants
                ),
            )
