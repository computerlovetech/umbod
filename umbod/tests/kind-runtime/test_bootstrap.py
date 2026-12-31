import json
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from urllib.request import Request
from uuid import UUID

import pytest
from starlette.testclient import TestClient

import bootstrap
from setup_installed_runtime import build_package
from umbod.config import load_server_app_config
from umbod.rest.main import create_app


class BootstrapResponse(BytesIO):
    def __init__(self, content: bytes, status: int) -> None:
        super().__init__(content)
        self.status = status


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    source = Path(__file__).with_name("connector") / "connector.py.in"
    package = tmp_path.resolve() / "package"
    build_package("connector", {"echo": {"connector.py": source.read_text(encoding="utf-8")}}, package)
    info, = package.glob("*.dist-info")
    selection = {"name": "kind-echo", "dist_info": str(info), "directories": ["echo"]}
    monkeypatch.setenv("UMBOD_DATA_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "echo-bootstrap-test")
    monkeypatch.setenv("UMBOD_INSTALLED_CONNECTORS", json.dumps({"generation": 1, "packages": [selection]}))
    monkeypatch.setenv("UMBOD_PUBLIC_SITE_ORIGIN", "https://umbod.example.invalid")
    monkeypatch.setenv("UMBOD_TEST_API_BASE_URL", "http://testserver")
    monkeypatch.delenv("UMBOD_TEST_PUBLIC_SITE_ORIGIN", raising=False)
    settings = load_server_app_config(str(tmp_path / ".env"))
    settings.rest.metrics_enabled = False
    settings.mcp.metrics_enabled = False
    with TestClient(create_app(settings)) as client:
        @contextmanager
        def open_request(request: Request | str, *, timeout: int) -> Iterator[BootstrapResponse]:
            assert timeout > 0
            if isinstance(request, str):
                request = Request(request)
            result = client.request(
                request.get_method(), request.full_url, content=request.data, headers=dict(request.header_items()),
            ).raise_for_status()
            with BootstrapResponse(result.content, result.status_code) as response:
                yield response

        monkeypatch.setattr(bootstrap, "urlopen", open_request)
        yield client


def test_bootstrap_reviews_installed_echo_and_grants_only_its_tool(api: TestClient) -> None:
    identifier = bootstrap.installed_echo("http://testserver")
    assert str(UUID(identifier)) == identifier
    url = f"/api/admin/connectors/sdk/{identifier}"
    before = api.get(f"{url}/configuration").raise_for_status().json()
    assert not before["configured"] and not before["published"]
    bootstrap.main()
    saved = api.get(f"{url}/configuration").raise_for_status().json()
    assert saved["published"] and saved["values"] == {"instance_name": "Kind"}
    assert saved["revision"] != before["revision"]
    bootstrap.main()
    assert api.get(f"{url}/configuration").raise_for_status().json() == saved
    admin, = api.get("/api/admin/groups").raise_for_status().json()["groups"]
    assert admin["group_id"] == "admin"
    path = f"/api/admin/permissions/targets/group/{admin['instance_id']}/connector-grants"
    grants = api.get(path).raise_for_status().json()
    assert grants["connectors"] == []
    assert grants["direct"] == [{
        "connector_id": f"sdk:{identifier}", "capability_kind": "tool", "capability_key": "echo",
    }]
    mappings = "/api/admin/system-settings/provider-group-mappings"
    assert api.get(mappings).raise_for_status().json()["mappings"] == []
    bootstrap.seed_signed_group_mappings("http://testserver")
    assert api.get(mappings).raise_for_status().json()["mappings"] == [{"external_value": "admin", "group_id": "admin"}]
