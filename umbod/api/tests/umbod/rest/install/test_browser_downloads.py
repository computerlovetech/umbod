import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient


_ROOT = Path(__file__).resolve().parents[6]
_SKILL = (_ROOT / "skills/integrations/run-diagnostics/SKILL.md").read_bytes()
_LICENSE = (_ROOT / "LICENSE").read_bytes()
_CLAUDE_PATH = "/api/install/v1/browser/claude/plugin.zip"
_CHATGPT_PATH = "/api/install/v1/browser/chatgpt/skill.zip"


def test_claude_download_contains_the_plugin_at_archive_root(client: TestClient) -> None:
    response = client.get(
        _CLAUDE_PATH + "?endpoint=https://unconfigured.test/mcp",
        headers={"Host": "unconfigured.test", "X-Forwarded-Host": "unconfigured.test"},
    )
    assert response.status_code == 200
    assert client.get(_CLAUDE_PATH).content == response.content
    with ZipFile(BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {
            ".claude-plugin/plugin.json", ".mcp.json", "skills/run-diagnostics/SKILL.md",
            "skills/create-portable-connector/SKILL.md", "LICENSE",
        }
        manifest = json.loads(archive.read(".claude-plugin/plugin.json"))
        assert manifest["name"] == "umbod"
        assert manifest["mcpServers"] == "./.mcp.json"
        assert manifest["skills"] == "./skills/"
        assert json.loads(archive.read(".mcp.json")) == {
            "mcpServers": {"umbod": {"type": "http", "url": "https://configured.test/team/mcp"}},
        }
        assert archive.read("skills/run-diagnostics/SKILL.md") == _SKILL
        authoring = (_ROOT / "skills/integrations/create-portable-connector/SKILL.md").read_bytes()
        assert archive.read("skills/create-portable-connector/SKILL.md") == authoring
        assert b"umbod://admin/portable-connectors/authoring" in authoring
        assert archive.read("LICENSE") == _LICENSE


def test_chatgpt_download_contains_a_standalone_skill_folder(client: TestClient) -> None:
    response = client.get(_CHATGPT_PATH)
    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {"run-diagnostics/SKILL.md", "run-diagnostics/LICENSE"}
        assert archive.read("run-diagnostics/SKILL.md") == _SKILL
        assert archive.read("run-diagnostics/LICENSE") == _LICENSE


@pytest.mark.parametrize(("path", "filename"), [
    (_CLAUDE_PATH, "umbod-claude-plugin.zip"),
    (_CHATGPT_PATH, "umbod-chatgpt-skill.zip"),
])
def test_browser_downloads_are_public_attachments_with_matching_head_headers(
    client: TestClient, path: str, filename: str,
) -> None:
    response = client.get(path)
    head = client.head(path)
    assert response.status_code == head.status_code == 200
    assert head.content == b""
    expected = {
        "content-type": "application/zip",
        "content-length": str(len(response.content)),
        "content-disposition": f'attachment; filename="{filename}"',
        "cache-control": "no-store",
        "x-content-type-options": "nosniff",
    }
    for key, value in expected.items():
        assert response.headers[key] == head.headers[key] == value
    assert "set-cookie" not in response.headers
    assert "set-cookie" not in head.headers


@pytest.mark.parametrize(("method", "path"), [
    ("POST", _CLAUDE_PATH),
    ("POST", _CHATGPT_PATH),
    ("GET", _CLAUDE_PATH + "/other"),
    ("HEAD", "/api/install/v1/browser/chatgpt/plugin.zip"),
])
def test_browser_public_downloads_do_not_exempt_other_requests(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, path).status_code == 401
