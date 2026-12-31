from collections.abc import Sequence

from umbod.core.filesystem.authorization.managed import FilesystemCaller
from umbod.core.filesystem.access import CallerNodeSummary
from umbod.core.filesystem.authorization import PermissionDenied
from umbod.core.filesystem.browsing import NodeInspection, NodeSummary
from umbod.core.filesystem.models import NodeId, RootParent
from umbod.core.filesystem.sharing import ShareableNodeSharingSummary

from ..ports import FilesystemServiceFactory
from .models import AuthorizedSharingMetadata, FilesystemNodeSummary, RestrictedSharingMetadata


def require_current_nodes(expected: Sequence[NodeSummary], current: Sequence[NodeSummary]) -> None:
    if len(expected) != len(current):
        raise PermissionDenied()
    for old, new in zip(expected, current, strict=True):
        if old.id != new.id or old.revision != new.revision or old.parent_id != new.parent_id:
            raise PermissionDenied()


async def current_projection(
    services: FilesystemServiceFactory, caller: FilesystemCaller, nodes: Sequence[NodeSummary],
) -> list[CallerNodeSummary]:
    projected = await services.access().enrich_nodes(caller, nodes)
    require_current_nodes(nodes, projected)
    return projected


async def enrich_nodes(
    services: FilesystemServiceFactory, caller: FilesystemCaller, nodes: Sequence[NodeSummary],
) -> list[FilesystemNodeSummary]:
    projected = await current_projection(services, caller, nodes)
    return await enrich_projected_nodes(services, caller, projected)


async def enrich_children(
    services: FilesystemServiceFactory, caller: FilesystemCaller, parent_id: NodeId, entries: Sequence[NodeSummary],
) -> list[FilesystemNodeSummary]:
    ids = (parent_id, *(entry.id for entry in entries))
    projected = await services.access().nodes_by_id(caller, ids)
    children = projected[1:]
    require_current_nodes(entries, children)
    if any(child.parent_id != parent_id for child in children):
        raise PermissionDenied()
    return await enrich_projected_nodes(services, caller, children)


async def enrich_browse(
    services: FilesystemServiceFactory, caller: FilesystemCaller, inspection: NodeInspection, entries: Sequence[NodeSummary],
) -> list[FilesystemNodeSummary]:
    path = inspection.breadcrumbs.items
    ids = tuple(item.id for item in path) + tuple(entry.id for entry in entries)
    projected = await services.access().nodes_by_id(caller, ids)
    parent: NodeId | RootParent = RootParent()
    for item, node in zip(path, projected[:len(path)], strict=True):
        if item.id != node.id or node.parent_id != parent or item.name != node.name or item.kind != node.kind:
            raise PermissionDenied()
        parent = node.id
    results = projected[len(path) - 1:]
    require_current_nodes([inspection.node, *entries], results)
    return await enrich_projected_nodes(services, caller, results)


async def enrich_projected_nodes(
    services: FilesystemServiceFactory, caller: FilesystemCaller, nodes: Sequence[CallerNodeSummary],
) -> list[FilesystemNodeSummary]:
    node_ids = tuple(dict.fromkeys(node.id for node in nodes if node.permissions.can_share))
    indexed = {}
    if node_ids:
        summaries = await services.sharing().summarize_nodes(caller, node_ids)
        indexed = {summary.node_id: summary for summary in summaries.nodes}
        if len(indexed) != len(summaries.nodes) or set(indexed) != set(node_ids):
            raise ValueError("Invalid sharing summary response")
    enriched: list[FilesystemNodeSummary] = []
    for node in nodes:
        summary = indexed.get(node.id)
        metadata = (
            AuthorizedSharingMetadata(can_share=True, grants=summary.grants)
            if node.permissions.can_share and isinstance(summary, ShareableNodeSharingSummary)
            else RestrictedSharingMetadata(can_share=False)
        )
        enriched.append(FilesystemNodeSummary(
            **node.model_dump(), view_url=services.view_url(node.id) if node.permissions.can_discover else None,
            sharing=metadata,
        ))
    return enriched
