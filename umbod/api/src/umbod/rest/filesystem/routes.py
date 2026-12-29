from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from fastapi.responses import StreamingResponse

from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem import FilesystemCreation
from umbod.core.filesystem.browsing import Breadcrumbs, FilesystemBrowsing
from umbod.core.filesystem.content import FilesystemContent
from umbod.core.filesystem.browsing.exploration import FilesystemBrowser

from umbod.core.filesystem.access import CallerNodeSummary
from umbod.core.filesystem.homes import HomeService

from umbod.core.filesystem.namespaces import NamespaceService, NamespaceSummary
from umbod.rest.pagination import PAGE_PARAMETERS, PAGE_RESPONSES, CollectionPage, Complete, Paging
from .access import Access, CallerBrowseResult
from .deps import (
    get_filesystem_browsing, get_filesystem_caller, get_filesystem_creation, get_filesystem_homes,
    get_filesystem_content, get_filesystem_explorer, get_filesystem_browse_node_id,
    get_filesystem_download_delivery, get_filesystem_namespaces,
)
from .deletion import router as deletion_router
from .metadata import router as metadata_router
from .downloads import DOWNLOAD_RESPONSES, download_response
from .errors import filesystem_errors
from .models import ChildrenResponse, CreateDirectoryRequest, CreatedDirectory
from .uploads import router as uploads_router
from .sharing import router as sharing_router

router = APIRouter(tags=["filesystem"])

Caller = Annotated[CallerSnapshot, Depends(get_filesystem_caller)]
Browsing = Annotated[FilesystemBrowsing, Depends(get_filesystem_browsing)]
Creation = Annotated[FilesystemCreation, Depends(get_filesystem_creation)]
Content = Annotated[FilesystemContent, Depends(get_filesystem_content)]


@router.get(
    "/browse", response_model=CallerBrowseResult,
    openapi_extra={"parameters": [{
        "name": "node_id", "in": "query", "required": False,
        "description": "Node to browse; omit to browse personal files.",
        "schema": {"type": "string", "format": "uuid"},
    }]},
)
async def browse(
    caller: Caller,
    explorer: Annotated[FilesystemBrowser, Depends(get_filesystem_explorer)],
    node_id: Annotated[UUID, Depends(get_filesystem_browse_node_id)],
    access: Access,
) -> CallerBrowseResult:
    with filesystem_errors():
        result = await explorer.browse_node(caller, node_id)
        nodes = await access.enrich_nodes(caller, [result.node, *result.entries])
        return CallerBrowseResult(
            **result.model_dump(exclude={"node", "entries"}), node=nodes[0], entries=nodes[1:],
        )


_LIST_RESPONSES = {
    **PAGE_RESPONSES,
    500: {"description": "Filesystem operation failed"},
    503: {"description": "Filesystem policy unavailable"},
}


@router.get(
    "/shared-with-me", openapi_extra=PAGE_PARAMETERS, responses=_LIST_RESPONSES,
    description="Lists discoverable items with a direct user or group grant. An undiscoverable parent "
    "is represented by an empty object; namespace location is restricted if its root is undiscoverable.",
)
async def list_shared_with_me(
    caller: Caller, access: Access, response: Response, paging: Paging,
) -> CollectionPage[CallerNodeSummary] | ChildrenResponse:
    with filesystem_errors():
        nodes = await access.list_shared_with_me(caller)
    response.headers["Cache-Control"] = "no-store"
    page = paging.select(nodes, "filesystem.shared-with-me", parent="", caller=caller.caller)
    return ChildrenResponse(nodes=nodes) if isinstance(page, Complete) else page


@router.get("/namespaces")
async def list_namespaces(
    caller: Caller, response: Response,
    namespaces: Annotated[NamespaceService, Depends(get_filesystem_namespaces)],
) -> dict[str, list[NamespaceSummary]]:
    with filesystem_errors():
        result = await namespaces.list(caller)
    response.headers["Cache-Control"] = "no-store"
    return {"namespaces": result}


@router.get("/nodes/{node_id}", response_model=CallerNodeSummary)
async def get_node(node_id: UUID, caller: Caller, browsing: Browsing, response: Response, access: Access) -> CallerNodeSummary:
    with filesystem_errors():
        node = await browsing.get_node(caller, node_id)
    response.headers["ETag"] = f'"{node.revision}"'
    with filesystem_errors():
        return (await access.enrich_nodes(caller, [node]))[0]


@router.get("/nodes/{node_id}/breadcrumbs", response_model=Breadcrumbs)
async def get_breadcrumbs(node_id: UUID, caller: Caller, browsing: Browsing) -> Breadcrumbs:
    with filesystem_errors():
        return await browsing.get_breadcrumbs(caller, node_id)


@router.get(
    "/nodes/{parent_id}/children", openapi_extra=PAGE_PARAMETERS,
    responses={
        **_LIST_RESPONSES,
        409: {"description": "Invalid filesystem node kind"},
        422: {
            "description": "Invalid parent ID or pagination request",
            "content": {"application/json": {"schema": {"anyOf": [
                {"$ref": "#/components/schemas/HTTPValidationError"},
                {"$ref": "#/components/schemas/PaginationError"},
            ]}}},
        },
    },
)
async def list_children(
    parent_id: UUID, caller: Caller, browsing: Browsing, access: Access, paging: Paging,
) -> CollectionPage[CallerNodeSummary] | ChildrenResponse:
    with filesystem_errors():
        nodes = await access.enrich_nodes(caller, await browsing.list_children(caller, parent_id))
    page = paging.select(nodes, "filesystem.children", str(parent_id), caller=caller.caller)
    return ChildrenResponse(nodes=nodes) if isinstance(page, Complete) else page


@router.get(
    "/nodes/{node_id}/content", response_class=StreamingResponse, responses=DOWNLOAD_RESPONSES,
    openapi_extra={"parameters": [{
        "name": "delivery", "in": "query", "required": False,
        "description": "Use auto for storage redirects when available, or stream for authorized API-proxied content.",
        "schema": {"type": "string", "enum": ["auto", "stream"], "default": "auto"},
    }]},
)
async def get_content(
    node_id: UUID, caller: Caller, content: Content,
    delivery: Annotated[Literal["auto", "stream"], Depends(get_filesystem_download_delivery)],
) -> Response:
    with filesystem_errors():
        download = (
            await content.open_download(caller, node_id)
            if delivery == "stream" else await content.prepare_download(caller, node_id)
        )
    return await download_response(download)


@router.post("/nodes/{parent_id}/directories", response_model=CreatedDirectory, status_code=201)
async def create_directory(
    parent_id: UUID, body: CreateDirectoryRequest, caller: Caller, creation: Creation, access: Access,
) -> CreatedDirectory:
    with filesystem_errors():
        node = await creation.create_directory_with_inheritance(
            caller, parent_id, body.name, body.metadata.to_core_metadata(), body.inheritance,
        )
        created = (await access.enrich_nodes(caller, [node]))[0]
        return CreatedDirectory(**created.model_dump(), inheritance=body.inheritance)


@router.post("/home", response_model=CallerNodeSummary)
async def home(
    caller: Caller, response: Response, access: Access,
    homes: Annotated[HomeService, Depends(get_filesystem_homes)],
) -> CallerNodeSummary:
    with filesystem_errors():
        node = await homes.get_or_provision(caller)
        result = (await access.enrich_nodes(caller, [node]))[0]
    response.headers["Cache-Control"] = "no-store"
    return result


router.include_router(sharing_router)
router.include_router(deletion_router)
router.include_router(metadata_router)
router.include_router(uploads_router)
