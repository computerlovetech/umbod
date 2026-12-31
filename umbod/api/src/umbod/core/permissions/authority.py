from dataclasses import dataclass

from umbod.core.callers import CallerSnapshot
from umbod.core.group_grants.authorization import (
    GrantAuthorizationContext, InvalidManagedCredential, authorize_in_session, ensure_unexpired,
)
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry, ManagedCredential
from umbod.core.group_grants.sources import (
    GrantSources, resolve_caller_sources, resolve_grant_sources,
)
from umbod.core.groups.models import GroupInstance
from umbod.core.persistence import ReadPlan, ReadSession
from umbod.core.system_settings.target_exposure import NO_TARGET_EXPOSURE, TargetExposure, read_target_exposure

from .domain import ConnectorCapabilityRef, ConnectorToolRef, GroupPermissionSet, _capability_sort_key
from .stores.reads import (
    _capability_kind,
    plan_capability_permission_reads,
    read_capability_revision,
    read_capability_rows,
)
from .stores.schema import CapabilityPermissionRecord, CapabilityRecipient


@dataclass(frozen=True, slots=True)
class ConnectorGrantEvidence:
    ref: ConnectorCapabilityRef
    source: GrantTarget
    grant_id: str


@dataclass(frozen=True, slots=True)
class GroupConnectorGrantEvidence(ConnectorGrantEvidence):
    group_id: str


@dataclass(frozen=True, slots=True)
class ConnectorGrantSnapshot:
    target: GrantTarget
    revision: int
    direct: tuple[ConnectorCapabilityRef, ...]
    inherited: tuple[GroupPermissionSet, ...]
    memberships: tuple[GroupInstance, ...]
    evidence: tuple[ConnectorGrantEvidence, ...]
    target_exposure: TargetExposure = NO_TARGET_EXPOSURE

    def __post_init__(self) -> None:
        if tuple(item.group_id for item in self.memberships) != tuple(
            item.group_id for item in self.inherited
        ):
            raise ValueError("Memberships and inherited grants must align")

    @property
    def capabilities(self) -> tuple[ConnectorCapabilityRef, ...]:
        effective = set(self.direct)
        for group in self.inherited:
            effective.update(group.capabilities)
        return tuple(sorted(effective, key=_capability_sort_key))

    @property
    def tools(self) -> tuple[ConnectorToolRef, ...]:
        return tuple(
            ConnectorToolRef.from_capability(ref)
            for ref in self.capabilities
            if ref.capability_kind == "tool"
        )

    def granting_groups(self, ref: ConnectorCapabilityRef) -> frozenset[str]:
        return frozenset(
            item.group_id for item in self.evidence
            if isinstance(item, GroupConnectorGrantEvidence) and item.ref == ref
        )

    def grant_ids(self, ref: ConnectorCapabilityRef) -> frozenset[str]:
        return frozenset(item.grant_id for item in self.evidence if item.ref == ref)


async def read_group_capability_rows(
    session: ReadSession, group_ids: tuple[str, ...],
) -> tuple[CapabilityPermissionRecord, ...]:
    if not group_ids:
        return ()
    plan = ReadPlan()
    handles = plan_capability_permission_reads(plan, group_ids)
    results = await plan.execute(session)
    return tuple(row for handle in handles for row in results.get(handle))


def _ref(row: CapabilityPermissionRecord) -> ConnectorCapabilityRef:
    return ConnectorCapabilityRef(
        row.connector_id, _capability_kind(row.capability_kind), row.capability_key
    )


async def _group_evidence(
    session: ReadSession, sources: GrantSources,
) -> tuple[GroupConnectorGrantEvidence, ...]:
    groups = {
        group.group_id: target
        for group, target in zip(sources.groups, sources.inherited_targets, strict=True)
    }
    rows = await read_group_capability_rows(session, tuple(groups))
    ordered = sorted(rows, key=lambda row: (
        row.target_id, row.connector_id, row.capability_kind, row.capability_key
    ))
    return tuple(
        GroupConnectorGrantEvidence(_ref(row), groups[row.target_id], row.grant_id, row.target_id)
        for row in ordered
    )


class ConnectorProjectionUnavailable(Exception):
    def __init__(self, context: GrantAuthorizationContext) -> None:
        super().__init__("Connector grants unavailable")
        self.context = context


async def connector_snapshot_in_session(
    session: ReadSession,
    credential: ManagedCredential,
    *, registry: GrantTargetRegistry,
) -> tuple[GrantAuthorizationContext, ConnectorGrantSnapshot]:
    context = await authorize_in_session(session, credential, registry=registry)
    try:
        snapshot = await connector_snapshot_for_sources(session, context.sources, registry=registry)
    except InvalidManagedCredential:
        raise
    except Exception as error:
        ensure_unexpired(context)
        raise ConnectorProjectionUnavailable(context) from error
    ensure_unexpired(context)
    return context, snapshot


def _inherited_permissions(
    memberships: tuple[GroupInstance, ...], evidence: tuple[GroupConnectorGrantEvidence, ...],
) -> tuple[GroupPermissionSet, ...]:
    inherited: dict[str, list[ConnectorCapabilityRef]] = {group.group_id: [] for group in memberships}
    for item in evidence:
        inherited[item.group_id].append(item.ref)
    return tuple(GroupPermissionSet(key, (), tuple(refs)) for key, refs in inherited.items())


async def connector_snapshot_for_sources(
    session: ReadSession, sources: GrantSources, *, registry: GrantTargetRegistry,
) -> ConnectorGrantSnapshot:
    for source in sources.all_targets:
        registry.require(source, "connectors")
    target = sources.direct_target
    memberships = sources.groups
    group = sources.direct_group
    recipient = CapabilityRecipient(
        target_kind=target.kind,
        target_id=group.group_id if group is not None else target.target_id,
    )
    rows = await read_capability_rows(session, recipient)
    direct = tuple(
        GroupConnectorGrantEvidence(_ref(row), target, row.grant_id, group.group_id)
        if group is not None else ConnectorGrantEvidence(_ref(row), target, row.grant_id)
        for row in rows
    )
    revision = await read_capability_revision(session, recipient)
    evidence = await _group_evidence(session, sources)
    return ConnectorGrantSnapshot(
        target=target,
        revision=revision,
        direct=tuple(item.ref for item in direct),
        memberships=memberships,
        inherited=_inherited_permissions(memberships, evidence),
        evidence=direct + evidence,
        target_exposure=await read_target_exposure(session, target, registry=registry),
    )


async def connector_snapshot_for_caller(
    session: ReadSession, caller: CallerSnapshot, *, registry: GrantTargetRegistry,
) -> ConnectorGrantSnapshot | None:
    sources = await resolve_caller_sources(session, caller, registry=registry)
    if sources is None:
        return None
    return await connector_snapshot_for_sources(session, sources, registry=registry)


async def read_connector_grants_in_session(
    session: ReadSession,
    target: GrantTarget,
    *, registry: GrantTargetRegistry,
) -> ConnectorGrantSnapshot:
    registry.require(target, "connectors")
    sources = await resolve_grant_sources(session, target, registry=registry)
    return await connector_snapshot_for_sources(session, sources, registry=registry)
