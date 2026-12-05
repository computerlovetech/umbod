from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from starlette._utils import get_route_path
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response
from starlette.routing import Match, Route
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

from umbod.core.access_logging.adapters.routing import DispatchRoute, select_access_route

_BUNDLED_ASSETS = Path(__file__).with_name("frontend_assets")
_APP_SHELL = "200.html"
_APP_CONFIG = "app-config.json"
_NO_STORE = "no-store"
_IMMUTABLE = "public, max-age=31536000, immutable"


class _FrontendRoute(Route):
    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] != "http":
            return Match.NONE, {}
        namespace = get_route_path(scope).lstrip("/").partition("/")[0]
        if namespace in {"api", "system"}:
            return Match.NONE, {}
        return super().matches(scope)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        select_access_route(scope, DispatchRoute.FRONTEND)
        await super().handle(scope, receive, send)


def _mcp_base_url(origin: str) -> str:
    if any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in origin):
        raise ValueError("MCP origin must be an HTTP(S) origin")
    parsed = urlsplit(origin)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or any(character in origin for character in "?#\\@")
        or parsed.path not in {"", "/"}
        or parsed.port == 0
    ):
        raise ValueError("MCP origin must be an HTTP(S) origin")
    return origin.removesuffix("/")


def _safe_relative_path(path: str) -> bool:
    return (
        not path.startswith("/")
        and not any(character in path for character in "\\\x00:")
        and all(segment not in {".", ".."} for segment in path.split("/"))
    )


def _is_ui_path(path: str) -> bool:
    segments = path.split("/")
    return segments[0] not in {"_app", "icons"} and all("." not in segment for segment in segments)


async def _serve_frontend_file(request: Request, path: str, static_files: StaticFiles) -> Response:
    if not _safe_relative_path(path):
        raise HTTPException(status_code=404)
    try:
        response = await static_files.get_response(path, request.scope)
    except HTTPException as error:
        if error.status_code != 404 or not _is_ui_path(path):
            raise
        response = await static_files.get_response(_APP_SHELL, request.scope)
    response.headers["Cache-Control"] = (
        _IMMUTABLE if path.startswith("_app/immutable/") else _NO_STORE
    )
    return response


def _validate_assets_directory(assets_directory: Path) -> Path:
    assets_directory = assets_directory.resolve()
    if not (assets_directory / _APP_SHELL).is_file() or not (assets_directory / "_app").is_dir():
        raise ValueError(f"Umbod frontend build is missing 200.html or _app/: {assets_directory}")
    return assets_directory


def validate_frontend_assets() -> Path:
    return _validate_assets_directory(_BUNDLED_ASSETS)


def mount_frontend(
    app: FastAPI,
    *,
    mcp_origin: str,
    filesystem_preview_max_bytes: int,
    assets_directory: Path,
    filesystem_enabled: bool,
) -> None:
    assets_directory = _validate_assets_directory(assets_directory)
    if type(filesystem_preview_max_bytes) is not int or not 1 <= filesystem_preview_max_bytes <= 2**53 - 1:
        raise ValueError("Filesystem preview limit must be a positive JavaScript-safe integer")
    if type(filesystem_enabled) is not bool:
        raise ValueError("Filesystem enabled setting must be a boolean")
    public_config = {
        "mode": "local",
        "apiBaseUrl": "/api",
        "mcpBaseUrl": _mcp_base_url(mcp_origin),
        "filesystemEnabled": filesystem_enabled,
        "filesystemPreviewMaxBytes": filesystem_preview_max_bytes,
        "logout": None,
    }
    static_files = StaticFiles(directory=assets_directory)

    async def serve_frontend(request: Request) -> Response:
        path = request.path_params["frontend_path"]
        if path == _APP_CONFIG:
            response = JSONResponse(public_config, headers={"Cache-Control": _NO_STORE})
            if request.method == "HEAD":
                return Response(headers=dict(response.headers))
            return response
        return await _serve_frontend_file(request, path, static_files)

    app.router.routes.append(
        _FrontendRoute("/{frontend_path:path}", serve_frontend, methods=["GET"], include_in_schema=False)
    )
