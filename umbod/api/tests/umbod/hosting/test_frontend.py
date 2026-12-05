from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from umbod.hosting.frontend import mount_frontend


_APP_SHELL = "<html><title>Umbod workspace</title></html>"


@pytest.fixture
def assets_directory(tmp_path: Path) -> Path:
    build = tmp_path / "build"
    immutable = build / "_app" / "immutable"
    immutable.mkdir(parents=True)
    (build / "200.html").write_text(_APP_SHELL)
    (build / "_app" / "version.json").write_text('{"version": "current"}')
    (immutable / "app.DSw8d097.js").write_text("export {};")
    icons = build / "icons"
    icons.mkdir()
    (icons / "umbod.svg").write_text("<svg/>")
    return build


@pytest.fixture
def frontend_client(assets_directory: Path) -> Iterator[TestClient]:
    app = FastAPI()

    @app.get("/api/example/")
    @app.get("/system/health")
    @app.get("/existing-route")
    def existing_route() -> dict[str, bool]:
        return {"backend": True}

    mount_frontend(
        app,
        mcp_origin="http://127.0.0.1:8411",
        filesystem_preview_max_bytes=1024,
        assets_directory=assets_directory,
        filesystem_enabled=True,
    )
    with TestClient(app) as client:
        yield client


def test_local_configuration_is_public_same_origin_and_not_cached(frontend_client: TestClient) -> None:
    response = frontend_client.get("/app-config.json")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "mode": "local",
        "apiBaseUrl": "/api",
        "mcpBaseUrl": "http://127.0.0.1:8411",
        "filesystemEnabled": True,
        "filesystemPreviewMaxBytes": 1024,
        "logout": None,
    }


@pytest.mark.parametrize("path", ["/", "/admin/connectors/test/configuration", "/200.html"])
def test_ui_navigation_gets_uncached_shell(frontend_client: TestClient, path: str) -> None:
    response = frontend_client.get(path)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("text/html")
    assert response.text == _APP_SHELL


@pytest.mark.parametrize("path", ["/app-config.json", "/admin/system-settings", "/_app/immutable/app.DSw8d097.js"])
def test_head_returns_get_headers_without_body(frontend_client: TestClient, path: str) -> None:
    get_response = frontend_client.get(path)
    response = frontend_client.head(path)

    assert response.status_code == get_response.status_code == 200
    for header in ("cache-control", "content-type", "content-length"):
        assert response.headers[header] == get_response.headers[header]
    assert response.content == b""


@pytest.mark.parametrize(
    "path,content,cache_control",
    [
        ("/_app/immutable/app.DSw8d097.js", "export {};", "public, max-age=31536000, immutable"),
        ("/_app/version.json", '{"version": "current"}', "no-store"),
        ("/icons/umbod.svg", "<svg/>", "no-store"),
    ],
)
def test_assets_keep_their_contents_and_cache_policy(
    frontend_client: TestClient, path: str, content: str, cache_control: str,
) -> None:
    response = frontend_client.get(path)

    assert response.status_code == 200
    assert response.text == content
    assert response.headers["cache-control"] == cache_control


@pytest.mark.parametrize("path", ["/api/example/", "/system/health", "/existing-route"])
def test_frontend_does_not_shadow_registered_routes(frontend_client: TestClient, path: str) -> None:
    response = frontend_client.get(path)

    assert response.status_code == 200
    assert response.json() == {"backend": True}


def test_frontend_does_not_intercept_api_slash_redirect(frontend_client: TestClient) -> None:
    response = frontend_client.get("/api/example", follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"].endswith("/api/example/")


@pytest.mark.parametrize("path", ["/api", "/api/missing", "/system", "/system/missing"])
def test_unknown_backend_paths_stay_not_found(frontend_client: TestClient, path: str) -> None:
    response = frontend_client.get(path)

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


@pytest.mark.parametrize("path", ["/_app/immutable/missing.js", "/_app/missing", "/icons/missing", "/missing.css"])
def test_missing_assets_do_not_get_shell(frontend_client: TestClient, path: str) -> None:
    assert frontend_client.get(path).status_code == 404


@pytest.mark.parametrize("path", ["/%2e%2e/private.txt", "/%2e%2e/dashboard", "/%2e%2e%5cprivate.txt"])
def test_paths_cannot_escape_asset_directory(frontend_client: TestClient, path: str) -> None:
    assert frontend_client.get(path).status_code == 404


def test_symlinks_cannot_serve_files_outside_build(
    assets_directory: Path, frontend_client: TestClient,
) -> None:
    outside = assets_directory.parent / "private.txt"
    outside.write_text("Not a public asset")
    try:
        (assets_directory / "symlink.txt").symlink_to(outside)
    except (NotImplementedError, OSError):
        pytest.skip("Filesystem cannot create symlinks")

    assert frontend_client.get("/symlink.txt").status_code == 404


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
def test_non_navigation_methods_do_not_get_shell(frontend_client: TestClient, method: str) -> None:
    response = frontend_client.request(method, "/admin/system-settings")

    assert response.status_code == 405


@pytest.mark.parametrize("missing", ["200.html", "_app"])
def test_frontend_registration_rejects_partial_build(tmp_path: Path, missing: str) -> None:
    if missing == "200.html":
        (tmp_path / "_app").mkdir()
    else:
        (tmp_path / "200.html").write_text(_APP_SHELL)

    with pytest.raises(ValueError, match="frontend build is missing"):
        mount_frontend(
            FastAPI(),
            mcp_origin="http://127.0.0.1:8411",
            filesystem_preview_max_bytes=1024,
            assets_directory=tmp_path,
            filesystem_enabled=True,
        )


@pytest.mark.parametrize(
    "origin,preview_limit,error",
    [
        ("http://user:password@127.0.0.1:8411", 1024, "MCP origin"),
        ("http://127.0.0.1:8411/mcp", 1024, "MCP origin"),
        ("http://127.0.0.1:8411", 0, "Filesystem preview limit"),
        ("http://127.0.0.1:8411", 2**53, "Filesystem preview limit"),
    ],
)
def test_frontend_registration_rejects_invalid_public_configuration(
    assets_directory: Path, origin: str, preview_limit: int, error: str,
) -> None:
    with pytest.raises(ValueError, match=error):
        mount_frontend(
            FastAPI(),
            mcp_origin=origin,
            filesystem_preview_max_bytes=preview_limit,
            assets_directory=assets_directory,
            filesystem_enabled=True,
        )


@pytest.mark.parametrize("enabled", [True, False])
def test_local_configuration_publishes_whether_the_filesystem_is_enabled(
    assets_directory: Path, enabled: bool,
) -> None:
    app = FastAPI()
    mount_frontend(
        app,
        mcp_origin="http://127.0.0.1:8411",
        filesystem_preview_max_bytes=1024,
        assets_directory=assets_directory,
        filesystem_enabled=enabled,
    )

    with TestClient(app) as client:
        assert client.get("/app-config.json").json()["filesystemEnabled"] is enabled


@pytest.mark.parametrize("enabled", ["false", 0, None])
def test_frontend_registration_rejects_non_boolean_filesystem_setting(
    assets_directory: Path, enabled: object,
) -> None:
    with pytest.raises(ValueError, match="Filesystem enabled"):
        mount_frontend(
            FastAPI(),
            mcp_origin="http://127.0.0.1:8411",
            filesystem_preview_max_bytes=1024,
            assets_directory=assets_directory,
            filesystem_enabled=enabled,  # type: ignore[arg-type]
        )
