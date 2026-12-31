from dataclasses import dataclass

from umbod.core.activation.domain import CapabilityActivationReader
from umbod.core.activation.stores.reads import ActivationReadState, plan_activation_reads
from umbod.core.activation.stores.schema import CapabilityActivationStateRecord
from umbod.core.callers import CallerSnapshot
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.group_grants.sources import resolve_caller_sources
from umbod.core.permissions.authority import connector_snapshot_for_sources
from umbod.core.permissions.ports import GroupPermissionLookup
from umbod.core.permissions.stores.reads import (
    PermissionReadState,
    plan_capability_permission_reads,
    plan_connector_permission_reads,
)
from umbod.core.permissions.stores.schema import (
    CapabilityPermissionRecord,
    GroupConnectorPermissionRecord,
)
from umbod.core.persistence import ReadPlan, ReadSession
from umbod.core.persistence.plan import ManyRead, ReadPlanOperations, ReadResults
from umbod.core.publishing.store import ConnectorPublicationReader
from umbod.core.publishing.stores.reads import PublicationReadState, plan_publication_reads
from umbod.core.publishing.stores.schema import PublicationStateRecord

from .shared import IndexedCapabilityPermissions


@dataclass(frozen=True)
class CatalogueReadState:
    publishing: ConnectorPublicationReader
    activations: CapabilityActivationReader
    permissions: GroupPermissionLookup


@dataclass(frozen=True)
class CatalogueStateReads:
    publications: tuple[ManyRead[PublicationStateRecord], ...]
    activations: tuple[ManyRead[CapabilityActivationStateRecord], ...]
    connector_permissions: tuple[ManyRead[GroupConnectorPermissionRecord], ...]
    capability_permissions: tuple[ManyRead[CapabilityPermissionRecord], ...]

    def resolve(self, results: ReadResults) -> CatalogueReadState:
        return CatalogueReadState(
            publishing=PublicationReadState(tuple(
                row for handle in self.publications for row in results.get(handle)
            )),
            activations=ActivationReadState(tuple(
                row for handle in self.activations for row in results.get(handle)
            )),
            permissions=PermissionReadState(
                tuple(row for handle in self.connector_permissions for row in results.get(handle)),
                tuple(row for handle in self.capability_permissions for row in results.get(handle)),
            ),
        )


async def read_catalogue_access(
    session: ReadSession, caller: CallerSnapshot, connector_ids: tuple[str, ...], *, registry: GrantTargetRegistry,
) -> tuple[CatalogueReadState, IndexedCapabilityPermissions]:
    sources = await resolve_caller_sources(session, caller, registry=registry)
    group_ids = caller.groups.group_ids if sources is None else tuple(group.group_id for group in sources.groups)
    plan = ReadPlan()
    reads = plan_catalogue_state(plan, connector_ids, group_ids, include_capabilities=sources is None)
    state = reads.resolve(await plan.execute(session))
    if sources is None:
        return state, await IndexedCapabilityPermissions.capture(state.permissions, group_ids)
    snapshot = await connector_snapshot_for_sources(session, sources, registry=registry)
    return state, await IndexedCapabilityPermissions.from_snapshot(state.permissions, snapshot)


def plan_catalogue_state(
    plan: ReadPlanOperations, connector_ids: tuple[str, ...], group_ids: tuple[str, ...],
    *, include_capabilities: bool,
) -> CatalogueStateReads:
    return CatalogueStateReads(
        publications=plan_publication_reads(plan, connector_ids),
        activations=plan_activation_reads(plan, connector_ids),
        connector_permissions=plan_connector_permission_reads(plan, group_ids),
        capability_permissions=plan_capability_permission_reads(plan, group_ids) if include_capabilities else (),
    )
