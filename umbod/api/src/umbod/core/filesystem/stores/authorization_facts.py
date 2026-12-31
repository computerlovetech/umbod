from itertools import batched
from typing import Literal

from umbod.core.persistence import AllFields, AllOf, AnyOf, Equals, OneOf, Predicate, Query, ReadPlan, ReadSession, Unordered

from ..authorization.discovery import AuthorizationGrant
from ..models import AccessGrant, Node, NodeId, Ownership, Principal, RootParent
from .schema import (
    BOUNDARY_NODE, BOUNDARY_TABLE, GRANT_ISSUER, GRANT_NODE, GRANT_PRINCIPAL, GRANT_TABLE, GRANT_TYPE,
    NODE_ID, NODE_TABLE, OWNER_NODE, OWNER_TABLE, GrantRecord,
)


async def read_lineages(session: ReadSession, node_ids: tuple[NodeId, ...]) -> dict[NodeId, Node]:
    nodes: dict[NodeId, Node] = {}
    pending = set(node_ids)
    while pending:
        parents: set[NodeId] = set()
        for batch in batched(sorted(map(str, pending)), 200):
            rows = await session.find_many(NODE_TABLE, Query(OneOf(NODE_ID, batch), AllFields(), Unordered()))
            for row in rows:
                node = row.payload
                nodes[node.id] = node
                if not isinstance(node.parent_id, RootParent):
                    parents.add(node.parent_id)
        pending = parents.difference(nodes)
    return nodes


def _principal_filter(principals: tuple[Principal, ...]) -> Predicate[GrantRecord]:
    ids: dict[tuple[str, str], list[str]] = {}
    for principal in principals:
        ids.setdefault((principal.type.value, principal.issuer), []).append(principal.id)
    return AnyOf(tuple(
        AllOf((Equals(GRANT_TYPE, kind), Equals(GRANT_ISSUER, issuer), OneOf(GRANT_PRINCIPAL, tuple(values))))
        for (kind, issuer), values in ids.items()
    ))


async def read_principal_grants(
    session: ReadSession, principals: frozenset[Principal], *, scope: set[NodeId] | Literal["anchors"],
) -> tuple[AccessGrant, ...]:
    grants: list[AccessGrant] = []
    for group in batched(principals, 200):
        predicate = _principal_filter(group)
        filters = (predicate,) if scope == "anchors" else (
            AllOf((predicate, OneOf(GRANT_NODE, batch))) for batch in batched(sorted(map(str, scope)), 200)
        )
        for condition in filters:
            rows = await session.find_many(GRANT_TABLE, Query(condition, AllFields(), Unordered()))
            grants.extend(row.payload for row in rows if row.payload.supported)
    return tuple(grants)


async def read_owners(session: ReadSession, node_ids: set[NodeId]) -> tuple[Ownership, ...]:
    owners: list[Ownership] = []
    for batch in batched(sorted(map(str, node_ids)), 200):
        rows = await session.find_many(OWNER_TABLE, Query(OneOf(OWNER_NODE, batch), AllFields(), Unordered()))
        owners.extend(row.payload for row in rows)
    return tuple(owners)


async def read_scoped_acls(
    session: ReadSession, node_ids: tuple[NodeId, ...], *, marker_only: tuple[NodeId, ...],
) -> tuple[tuple[Ownership, ...], tuple[AuthorizationGrant, ...], frozenset[NodeId]]:
    plan = ReadPlan()
    ids = sorted({str(value) for value in node_ids})
    owner_reads = []
    grant_reads = []
    boundary_reads = []
    for batch in batched(ids, 200):
        owner_reads.append(plan.find_many(
            OWNER_TABLE, Query(filter=OneOf(OWNER_NODE, batch), projection=AllFields(), ordering=Unordered()),
        ))
        grant_reads.append(plan.find_many(
            GRANT_TABLE, Query(filter=OneOf(GRANT_NODE, batch), projection=AllFields(), ordering=Unordered()),
        ))
    marker_ids = sorted(set(ids).union(str(value) for value in marker_only))
    for batch in batched(marker_ids, 200):
        boundary_reads.append(plan.find_many(
            BOUNDARY_TABLE, Query(filter=OneOf(BOUNDARY_NODE, batch), projection=AllFields(), ordering=Unordered()),
        ))
    results = await plan.execute(session)
    return (
        tuple(row.payload for read in owner_reads for row in results.get(read)),
        tuple(
            AuthorizationGrant.model_validate(row.payload, from_attributes=True)
            for read in grant_reads for row in results.get(read) if row.payload.supported
        ),
        frozenset(NodeId(row.node_id) for read in boundary_reads for row in results.get(read)),
    )


