import re
from collections.abc import Callable
from pathlib import Path
from typing import Literal, TypedDict

from fastapi import FastAPI, Request
from pydantic import AnyHttpUrl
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
_RESERVED_NAMESPACES = {
    "api", "system", "health", "metrics", "docs", "redoc", "openapi.json", "mcp", "oauth2", ".well-known",
}
_DNS_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
_DNS_NAME = re.compile(rf"(?:{_DNS_LABEL}\.)+{_DNS_LABEL}")
_RETURN_URL = re.compile(r"https://([a-zA-Z0-9.-]+)(?::([0-9]{1,5}))?/signed-out\.html")


class _PublicLogout(TypedDict):
    auth0Domain: str
    clientId: str
    returnTo: str


class _PublicConfig(TypedDict):
    mode: Literal["local", "configured"]
    apiBaseUrl: str
    mcpBaseUrl: str
    filesystemPreviewMaxBytes: int
    logout: _PublicLogout | None


class _FrontendRoute(Route):
    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] != "http":
            return Match.NONE, {}
        namespace = get_route_path(scope).lstrip("/").partition("/")[0]
        if namespace in _RESERVED_NAMESPACES:
            return Match.NONE, {}
        return super().matches(scope)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        select_access_route(scope, DispatchRoute.FRONTEND)
        await super().handle(scope, receive, send)


def _valid_origin(origin: str) -> bool:
    # Reject paths and credentials before URL parsing can normalize them away.
    if not re.fullmatch(r"https?://[^/\s\x00-\x1f\x7f?#\\@%]+(?<!:)/?", origin, re.IGNORECASE):
        return False
    return _valid_http_url(origin)


def _valid_http_url(url: str) -> bool:
    try:
        return AnyHttpUrl(url).port != 0
    except ValueError:
        return False


def _mcp_base_url(origin: str) -> str:
    if not _valid_origin(origin):
        raise ValueError("MCP origin must be an HTTP(S) origin")
    return origin.removesuffix("/")


def _valid_domain(domain: str) -> bool:
    return len(domain) <= 253 and _DNS_NAME.fullmatch(domain) is not None


def _valid_return_url(url: str) -> bool:
    match = _RETURN_URL.fullmatch(url)
    return (
        match is not None
        and _valid_domain(match[1])
        and (match[2] is None or 1 <= int(match[2]) <= 65535)
        and _valid_http_url(url)
    )


def _public_logout(auth0_domain: str, client_id: str, return_to: str) -> _PublicLogout | None:
    if auth0_domain == client_id == return_to == "":
        return None
    if not (
        _valid_domain(auth0_domain)
        and re.fullmatch(r"[^\s\x00-\x1f\x7f\ufeff\ud800-\udfff]+", client_id)
        and len(client_id.encode("utf-16-le")) // 2 <= 256
        and _valid_return_url(return_to)
    ):
        raise ValueError("Invalid public logout configuration")
    return {"auth0Domain": auth0_domain, "clientId": client_id, "returnTo": return_to}


def _safe_relative_path(path: str) -> bool:
    return (
        not path.startswith("/")
        and not re.search(r"[\\:\x00-\x1f\x7f]", path)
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
    if path.startswith("setup/"):
        response.headers["Referrer-Policy"] = "strict-origin"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    return response


def _validate_assets_directory(assets_directory: Path) -> Path:
    assets_directory = assets_directory.resolve()
    if not (assets_directory / _APP_SHELL).is_file() or not (assets_directory / "_app").is_dir():
        raise ValueError("Umbod frontend build is missing 200.html or _app/")
    return assets_directory


def validate_frontend_assets() -> Path:
    return _validate_assets_directory(_BUNDLED_ASSETS)


def mount_frontend(
    app: FastAPI,
    *,
    mcp_origin: str,
    filesystem_preview_max_bytes: int,
    assets_directory: Path,
) -> None:
    configure = _prepare_frontend(
        _validate_assets_directory(assets_directory),
        _public_config("local", mcp_origin, filesystem_preview_max_bytes),
    )
    configure(app)


def prepare_configured_frontend(
    *,
    mcp_origin: str,
    filesystem_preview_max_bytes: int,
    auth0_domain: str,
    client_id: str,
    return_to: str,
) -> Callable[[FastAPI], None]:
    assets_directory = validate_frontend_assets()
    config = _public_config("configured", mcp_origin, filesystem_preview_max_bytes)
    config["logout"] = _public_logout(auth0_domain, client_id, return_to)
    return _prepare_frontend(assets_directory, config)


def _public_config(
    mode: Literal["local", "configured"], mcp_origin: str, filesystem_preview_max_bytes: int,
) -> _PublicConfig:
    if type(filesystem_preview_max_bytes) is not int or not 1 <= filesystem_preview_max_bytes <= 2**53 - 1:
        raise ValueError("Filesystem preview limit must be a positive JavaScript-safe integer")
    return {
        "mode": mode,
        "apiBaseUrl": "/api",
        "mcpBaseUrl": _mcp_base_url(mcp_origin),
        "filesystemPreviewMaxBytes": filesystem_preview_max_bytes,
        "logout": None,
    }


def _prepare_frontend(assets_directory: Path, public_config: _PublicConfig) -> Callable[[FastAPI], None]:
    config_body = JSONResponse(public_config).body
    static_files = StaticFiles(directory=assets_directory)

    async def serve_frontend(request: Request) -> Response:
        path = request.path_params["frontend_path"]
        if path == _APP_CONFIG:
            return Response(
                content=b"" if request.method == "HEAD" else config_body,
                media_type="application/json",
                headers={"Cache-Control": _NO_STORE, "Content-Length": str(len(config_body))},
            )
        return await _serve_frontend_file(request, path, static_files)

    def configure(app: FastAPI) -> None:
        app.router.routes.append(
            _FrontendRoute("/{frontend_path:path}", serve_frontend, methods=["GET"], include_in_schema=False)
        )

    return configure
