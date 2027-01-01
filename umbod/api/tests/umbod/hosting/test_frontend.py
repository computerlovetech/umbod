from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from umbod.hosting import frontend
from umbod.hosting.frontend import mount_frontend, prepare_configured_frontend


_APP_SHELL = "<html><title>Umbod workspace</title></html>"


def _build_assets(tmp_path: Path) -> Path:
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


@pytest.fixture(scope="module")
def assets_directory(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build_assets(tmp_path_factory.mktemp("frontend"))


def _frontend_app(assets_directory: Path, *, configured: bool = False) -> FastAPI:
    app = FastAPI()

    @app.get("/api/example/")
    @app.get("/system/health")
    @app.get("/existing-route")
    def existing_route() -> dict[str, bool]:
        return {"backend": True}

    if configured:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(frontend, "validate_frontend_assets", lambda: assets_directory)
            configure = prepare_configured_frontend(
                mcp_origin="https://mcp.example.org/", filesystem_preview_max_bytes=1024,
                auth0_domain="", client_id="", return_to="",
            )
        configure(app)
        return app

    mount_frontend(
        app,
        mcp_origin="http://127.0.0.1:8411",
        filesystem_preview_max_bytes=1024,
        assets_directory=assets_directory,
    )
    return app


@pytest.fixture(scope="module", params=["local", "configured"])
def mode(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture(scope="module")
def _shared_app(assets_directory: Path, mode: str) -> FastAPI:
    return _frontend_app(assets_directory, configured=mode == "configured")


@pytest.fixture(scope="module")
def _shared_client(_shared_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(_shared_app) as client:
        yield client


@pytest.fixture
def frontend_client(_shared_client: TestClient, _shared_app: FastAPI) -> Iterator[TestClient]:
    headers = _shared_client.headers.copy()
    try:
        yield _shared_client
    finally:
        _shared_client.cookies.clear()
        _shared_client.headers = headers
        _shared_app.dependency_overrides.clear()


def test_configuration_is_public_same_origin_and_not_cached(
    frontend_client: TestClient, mode: str,
) -> None:
    response = frontend_client.get("/app-config.json", headers={"Host": "other.example.org"})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "mode": mode,
        "apiBaseUrl": "/api",
        "mcpBaseUrl": "http://127.0.0.1:8411" if mode == "local" else "https://mcp.example.org",
        "filesystemPreviewMaxBytes": 1024,
        "logout": None,
    }


@pytest.mark.parametrize("path", ["/", "/admin/connectors/test/configuration", "/200.html", "/apiary", "/docs-old"])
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


@pytest.mark.parametrize(
    "namespace", ["api", "system", "health", "metrics", "docs", "redoc", "openapi.json", "mcp", "oauth2", ".well-known"],
)
def test_unknown_backend_paths_stay_not_found(frontend_client: TestClient, namespace: str) -> None:
    response = frontend_client.get(f"/{namespace}/missing")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


@pytest.mark.parametrize("path", ["/metrics", "/metrics/", "/oauth2/", "/mcp", "/health/"])
def test_backend_roots_do_not_match_frontend(frontend_client: TestClient, path: str) -> None:
    assert frontend_client.post(path).status_code == 404
    assert frontend_client.get(path).status_code == 404


def test_setup_shell_retains_security_headers(frontend_client: TestClient) -> None:
    response = frontend_client.get("/setup/example")

    assert response.text == _APP_SHELL
    assert response.headers["referrer-policy"] == "strict-origin"
    assert response.headers["content-security-policy"] == "frame-ancestors 'none'"


@pytest.mark.parametrize("path", ["/signed-out.html", "/_app/immutable/missing.js", "/_app/missing", "/icons/missing", "/missing.css"])
def test_missing_assets_do_not_get_shell(frontend_client: TestClient, path: str) -> None:
    assert frontend_client.get(path).status_code == 404


@pytest.mark.parametrize("path", ["/%2e%2e/private.txt", "/%2e%2e/dashboard", "/%2e%2e%5cprivate.txt"])
def test_paths_cannot_escape_asset_directory(frontend_client: TestClient, path: str) -> None:
    assert frontend_client.get(path).status_code == 404


@pytest.mark.parametrize("client_id", ["a" * 256, "\U00010400" * 128], ids=["ascii", "supplementary"])
def test_configured_apps_isolate_public_logout_and_serve_standalone_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client_id: str,
) -> None:
    assets = _build_assets(tmp_path)
    (assets / "signed-out.html").write_text("Signed out")
    monkeypatch.setattr(frontend, "validate_frontend_assets", lambda: assets)
    app = FastAPI()
    return_to = "https://site.example.org:65535/signed-out.html"
    configure = prepare_configured_frontend(
        mcp_origin="https://public.example.org/",
        filesystem_preview_max_bytes=2**53 - 1,
        auth0_domain="auth.example.org",
        client_id=client_id,
        return_to=return_to,
    )
    configure(app)
    with TestClient(app) as client, TestClient(_frontend_app(assets, configured=True)) as other:
        assert other.get("/app-config.json").json()["logout"] is None
        assert client.get("/app-config.json").json() == {
            "mode": "configured",
            "apiBaseUrl": "/api",
            "mcpBaseUrl": "https://public.example.org",
            "filesystemPreviewMaxBytes": 2**53 - 1,
            "logout": {"auth0Domain": "auth.example.org", "clientId": client_id, "returnTo": return_to},
        }
        page = client.get("/signed-out.html")
        assert page.text == "Signed out"
        assert page.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "key,value",
    [
        ("auth0_domain", ""), ("auth0_domain", "localhost"), ("auth0_domain", "https://auth.example.org"),
        ("auth0_domain", "auth-.example.org"), ("auth0_domain", "a" * 64 + ".org"),
        ("auth0_domain", "a." * 126 + "io"), ("auth0_domain", "auth.example.org "),
        ("client_id", ""), ("client_id", "x" * 257), ("client_id", "x\x7f"), ("client_id", "x\x01"),
        ("client_id", "client id"), ("client_id", "x\n"),
        ("client_id", "x\ufeffy"), ("client_id", "x\ud800"),
        pytest.param("client_id", "\U00010400" * 128 + "x", id="client-id-257-utf16-units"),
        ("return_to", ""), ("return_to", "http://site.example.org/signed-out.html"),
        ("return_to", "https://user@site.example.org/signed-out.html"),
        ("return_to", "https://localhost/signed-out.html"),
        ("return_to", "https://999.999.999.999/signed-out.html"),
        ("return_to", "https://site.org/a/../signed-out.html"),
        ("return_to", "https://site.example.org:0/signed-out.html"),
        ("return_to", "https://site.example.org:65536/signed-out.html"),
        ("return_to", "https://site.example.org/signed-out.html?"),
        ("return_to", "https://site.example.org/signed-out.html#"),
        ("return_to", "https://site.example.org/signed-out.html\n"),
    ],
)
def test_invalid_logout_fails_before_mount_without_disclosing_values(
    assets_directory: Path, monkeypatch: pytest.MonkeyPatch, key: str, value: str,
) -> None:
    monkeypatch.setattr(frontend, "validate_frontend_assets", lambda: assets_directory)
    logout = {"auth0_domain": "auth.example.org", "client_id": "client", "return_to": "https://site.org/signed-out.html"}
    logout[key] = value

    with pytest.raises(ValueError, match=r"^Invalid public logout configuration$"):
        prepare_configured_frontend(mcp_origin="https://mcp.example.org", filesystem_preview_max_bytes=1, **logout)


def test_symlinks_cannot_serve_files_outside_build(tmp_path: Path) -> None:
    assets_directory = _build_assets(tmp_path)
    with TestClient(_frontend_app(assets_directory)) as frontend_client:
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
        )


@pytest.mark.parametrize(
    "origin,preview_limit,error",
    [
        ("http://user:password@127.0.0.1:8411", 1024, "MCP origin"),
        ("http://127.0.0.1:8411/mcp", 1024, "MCP origin"),
        ("https://example.org:private", 1024, "MCP origin"),
        ("https://[private]", 1024, "MCP origin"),
        ("https://[v1.invalid]", 1024, "MCP origin"),
        ("https://999.999.999.999", 1024, "MCP origin"),
        ("https://mcp.example.org/../", 1024, "MCP origin"),
        ("http://127.0.0.1:8411", 0, "Filesystem preview limit"),
        ("http://127.0.0.1:8411", 2**53, "Filesystem preview limit"),
    ],
)
def test_frontend_registration_rejects_invalid_public_configuration(
    assets_directory: Path, origin: str, preview_limit: int, error: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(frontend, "validate_frontend_assets", lambda: assets_directory)
    with pytest.raises(ValueError, match=error):
        prepare_configured_frontend(
            mcp_origin=origin, filesystem_preview_max_bytes=preview_limit,
            auth0_domain="", client_id="", return_to="",
        )
    with pytest.raises(ValueError, match=error):
        mount_frontend(
            FastAPI(),
            mcp_origin=origin,
            filesystem_preview_max_bytes=preview_limit,
            assets_directory=assets_directory,
        )
