from umbod.core.persistence import AllFields, OneOf, Query, ReadPlan, ReadSession, Unordered

from ..authorization.discovery import AuthorizationGrant
from ..models import NodeId, Ownership
from .schema import BOUNDARY_NODE, BOUNDARY_TABLE, GRANT_NODE, GRANT_TABLE, OWNER_NODE, OWNER_TABLE


async def read_scoped_acls(
    session: ReadSession, node_ids: tuple[NodeId, ...], *, marker_only: tuple[NodeId, ...],
) -> tuple[tuple[Ownership, ...], tuple[AuthorizationGrant, ...], frozenset[NodeId]]:
    plan = ReadPlan()
    ids = sorted({str(value) for value in node_ids})
    owner_reads = []
    grant_reads = []
    boundary_reads = []
    for offset in range(0, len(ids), 200):
        batch = tuple(ids[offset:offset + 200])
        owner_reads.append(plan.find_many(
            OWNER_TABLE, Query(filter=OneOf(OWNER_NODE, batch), projection=AllFields(), ordering=Unordered()),
        ))
        grant_reads.append(plan.find_many(
            GRANT_TABLE, Query(filter=OneOf(GRANT_NODE, batch), projection=AllFields(), ordering=Unordered()),
        ))
    marker_ids = sorted(set(ids).union(str(value) for value in marker_only))
    for offset in range(0, len(marker_ids), 200):
        batch = tuple(marker_ids[offset:offset + 200])
        boundary_reads.append(plan.find_many(
            BOUNDARY_TABLE, Query(filter=OneOf(BOUNDARY_NODE, batch), projection=AllFields(), ordering=Unordered()),
        ))
    results = await plan.execute(session)
    return (
        tuple(row.payload for read in owner_reads for row in results.get(read)),
        tuple(AuthorizationGrant.model_validate(row.payload.model_dump()) for read in grant_reads for row in results.get(read)),
        frozenset(NodeId(row.node_id) for read in boundary_reads for row in results.get(read)),
    )


