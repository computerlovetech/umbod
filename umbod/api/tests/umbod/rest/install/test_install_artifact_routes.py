import hashlib
import json
import re
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from umbod.config import AppConfig
from umbod.rest.main import create_app


@pytest.mark.parametrize(("harness", "catalog_path", "manifest_path"), [
    ("codex", ".agents/plugins/marketplace.json", ".codex-plugin"),
    ("claude-code", ".claude-plugin/marketplace.json", ".claude-plugin"),
])
def test_public_artifacts_match_the_harness_and_configured_endpoint(
    client: TestClient, harness: str, catalog_path: str, manifest_path: str, subtests: pytest.Subtests,
) -> None:
    prefix = f"/api/install/v1/{harness}"
    heads = {
        artifact: client.head(f"{prefix}/{artifact}")
        for artifact in ("package.zip", "package.sha256", "marketplace.txt", "endpoint.txt")
    }
    archive = client.get(prefix + "/package.zip")
    spoofed = client.get(
        prefix + "/package.zip?endpoint=https://attacker.test/mcp",
        headers={"Host": "attacker.test", "X-Forwarded-Host": "attacker.test"},
    )
    assert archive.status_code == spoofed.status_code == 200
    assert archive.content == spoofed.content
    assert archive.headers["content-type"] == "application/zip"
    assert archive.headers["content-disposition"] == f'attachment; filename="umbod-{harness}-package.zip"'
    checksum = client.get(prefix + "/package.sha256")
    assert checksum.text == hashlib.sha256(archive.content).hexdigest() + "\n"
    marketplace = client.get(prefix + "/marketplace.txt")
    assert re.fullmatch(r"umbod-[0-9a-f]{12}\n", marketplace.text)
    endpoint = client.get(prefix + "/endpoint.txt?endpoint=https://evil.test")
    assert endpoint.text == "https://configured.test/team/mcp\n"
    for response in (archive, checksum, marketplace, endpoint):
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "set-cookie" not in response.headers
    for response in (checksum, marketplace, endpoint):
        assert response.headers["content-type"] == "text/plain; charset=utf-8"
    for artifact, expected in (
        ("package.zip", archive), ("package.sha256", checksum),
        ("marketplace.txt", marketplace), ("endpoint.txt", client.get(prefix + "/endpoint.txt")),
    ):
        with subtests.test(artifact=artifact, method="HEAD"):
            response = heads[artifact]
            assert response.status_code == expected.status_code == 200
            assert response.content == b""
            for header in (
                "content-type", "content-length", "content-disposition", "cache-control", "x-content-type-options",
            ):
                assert response.headers[header] == expected.headers[header]

    with ZipFile(BytesIO(archive.content)) as package:
        mcp = json.loads(package.read("plugins/umbod/.mcp.json"))
        assert mcp == {"mcpServers": {"umbod": {"type": "http", "url": endpoint.text.strip()}}}
        assert all(entry.date_time == (1980, 1, 1, 0, 0, 0) for entry in package.infolist())
        assert all(entry.external_attr >> 16 == 0o100644 for entry in package.infolist())
        _assert_harness_resources(package, harness, catalog_path, manifest_path, marketplace.text.strip())


def _assert_harness_resources(
    package: ZipFile, harness: str, catalog_path: str, manifest_path: str, marketplace_name: str,
) -> None:
    root = Path(__file__).resolve().parents[6]
    catalog = json.loads(package.read(catalog_path))
    manifest = json.loads(package.read(f"plugins/umbod/{manifest_path}/plugin.json"))
    assert catalog["name"] == marketplace_name
    assert manifest["name"] == "umbod"
    assert manifest["skills"] == "./skills/"
    assert manifest["mcpServers"] == "./.mcp.json"
    if harness == "codex":
        assert catalog["plugins"][0]["source"] == {"source": "local", "path": "./plugins/umbod"}
        assert catalog["plugins"][0]["policy"] == {"installation": "AVAILABLE", "authentication": "ON_USE"}
    else:
        assert catalog["owner"]["name"] == "Computerlove"
        assert catalog["plugins"][0]["source"] == "./plugins/umbod"
    skills = {"run-diagnostics", "create-portable-connector"}
    assert {name for name in package.namelist() if name.startswith("plugins/umbod/skills/")} == {
        f"plugins/umbod/skills/{skill}/SKILL.md" for skill in skills
    }
    for skill in skills:
        canonical = root / "skills/integrations" / skill / "SKILL.md"
        assert package.read(f"plugins/umbod/skills/{skill}/SKILL.md") == canonical.read_bytes()
    assert package.read("plugins/umbod/LICENSE") == (root / "LICENSE").read_bytes()


def test_invalid_harness_does_not_bypass_authentication(client: TestClient, subtests: pytest.Subtests) -> None:
    for artifact in ("package.zip", "package.sha256", "marketplace.txt", "endpoint.txt"):
        for method in ("GET", "HEAD"):
            with subtests.test(method=method, artifact=artifact):
                assert client.request(method, f"/api/install/v1/unknown/{artifact}").status_code == 401


@pytest.mark.parametrize("endpoint", [
    "http://public.test", "https://user:private@configured.test", "https://configured.test?token=private", "",
])
def test_invalid_configured_endpoint_is_rejected_without_leaking_configuration(
    settings: AppConfig, endpoint: str,
) -> None:
    configured = settings.model_copy(update={
        "endpoints": settings.endpoints.model_copy(update={"mcp_base_url": endpoint}),
    })
    with TestClient(create_app(configured, [])) as client:
        response = client.get("/api/install/v1/codex/package.zip")
    assert response.status_code == 503
    assert response.json() == {"detail": "Installation endpoint is not configured"}
    assert response.headers["cache-control"] == "no-store"


def test_public_get_allowance_does_not_expose_other_paths(client: TestClient, subtests: pytest.Subtests) -> None:
    for path in (
        "/api/install/v1/codex/package.zip/evil", "/api/install/v1/codex/other",
        "/api/install/v2/codex/package.zip", "/api/install-other/v1/codex/package.zip",
        "/api/install/docs", "/api/me/profile", "/api/admin/users",
    ):
        with subtests.test(path=path):
            assert client.get(path).status_code == 401


def test_public_allowance_rejects_mutating_methods(client: TestClient, subtests: pytest.Subtests) -> None:
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        with subtests.test(method=method):
            assert client.request(method, "/api/install/v1/codex/package.zip").status_code == 401
