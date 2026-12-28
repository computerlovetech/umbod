import hashlib
import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from pydantic import ValidationError

from umbod.core.harness_plugins.ports import PackageResources
from umbod.core.harness_plugins.rendering import Harness
from umbod.core.harness_plugins.service import HarnessPackageService


class InMemoryPackageResourceReader:
    def __init__(self, resources: PackageResources) -> None:
        self._resources = resources

    def read(self) -> PackageResources:
        return self._resources


@pytest.fixture
def service() -> HarnessPackageService:
    reader = InMemoryPackageResourceReader(
        PackageResources(
            run_diagnostics_skill="run diagnostics skill", create_sdk_connector_skill="authoring skill", license_text="MIT",
        ),
    )
    return HarnessPackageService("https://configured.test/", reader)


@pytest.mark.parametrize("harness", ["codex", "claude-code"])
def test_service_renders_injected_resources_and_hashes_exact_zip(
    service: HarnessPackageService, harness: Harness,
) -> None:
    package = service.package(harness)
    assert service.checksum(harness) == hashlib.sha256(package).hexdigest()
    with ZipFile(BytesIO(package)) as archive:
        assert archive.read("plugins/umbod/skills/run-diagnostics/SKILL.md") == b"run diagnostics skill"
        assert archive.read("plugins/umbod/skills/create-sdk-connector/SKILL.md") == b"authoring skill"
        assert archive.read("plugins/umbod/LICENSE") == b"MIT"
        assert {name for name in archive.namelist() if name.startswith("plugins/umbod/skills/")} == {
            "plugins/umbod/skills/run-diagnostics/SKILL.md", "plugins/umbod/skills/create-sdk-connector/SKILL.md",
        }


@pytest.mark.parametrize(("harness", "manifest_path"), [
    ("codex", ".codex-plugin"), ("claude-code", ".claude-plugin"),
])
def test_package_has_stable_zip_metadata_and_plugin_links(
    service: HarnessPackageService, harness: Harness, manifest_path: str,
) -> None:
    with ZipFile(BytesIO(service.package(harness))) as archive:
        assert all(entry.date_time == (1980, 1, 1, 0, 0, 0) for entry in archive.infolist())
        assert all(entry.external_attr >> 16 == 0o100644 for entry in archive.infolist())
        manifest = json.loads(archive.read(f"plugins/umbod/{manifest_path}/plugin.json"))
        assert manifest["name"] == "umbod"
        assert manifest["skills"] == "./skills/"
        assert manifest["mcpServers"] == "./.mcp.json"


def test_claude_catalog_identifies_owner_and_plugin_source(service: HarnessPackageService) -> None:
    with ZipFile(BytesIO(service.package("claude-code"))) as archive:
        catalog = json.loads(archive.read(".claude-plugin/marketplace.json"))
        assert catalog["owner"]["name"] == "Computerlove"
        assert catalog["plugins"][0]["source"] == "./plugins/umbod"


def test_claude_browser_plugin_links_resources_at_archive_root(service: HarnessPackageService) -> None:
    with ZipFile(BytesIO(service.claude_browser_plugin())) as archive:
        assert set(archive.namelist()) == {
            ".claude-plugin/plugin.json", ".mcp.json", "skills/run-diagnostics/SKILL.md",
            "skills/create-sdk-connector/SKILL.md", "LICENSE",
        }
        manifest = json.loads(archive.read(".claude-plugin/plugin.json"))
        assert manifest["name"] == "umbod"
        assert manifest["mcpServers"] == "./.mcp.json"
        assert manifest["skills"] == "./skills/"
        assert archive.read("skills/run-diagnostics/SKILL.md") == b"run diagnostics skill"
        assert archive.read("skills/create-sdk-connector/SKILL.md") == b"authoring skill"
        assert archive.read("LICENSE") == b"MIT"


def test_chatgpt_browser_skill_contains_only_standalone_skill_and_license(service: HarnessPackageService) -> None:
    with ZipFile(BytesIO(service.chatgpt_browser_skill())) as archive:
        assert set(archive.namelist()) == {"run-diagnostics/SKILL.md", "run-diagnostics/LICENSE"}
        assert archive.read("run-diagnostics/SKILL.md") == b"run diagnostics skill"
        assert archive.read("run-diagnostics/LICENSE") == b"MIT"


@pytest.mark.parametrize("content", ["", " ", "x" * 262145], ids=["empty", "blank", "oversized"])
@pytest.mark.parametrize("field", ["run_diagnostics_skill", "create_sdk_connector_skill"])
def test_resource_boundary_rejects_invalid_skill_content(content: str, field: str) -> None:
    resources = {"run_diagnostics_skill": "diagnostics", "create_sdk_connector_skill": "authoring", "license_text": "MIT"}
    with pytest.raises(ValidationError) as error:
        PackageResources.model_validate({**resources, field: content})
    assert [detail["loc"] for detail in error.value.errors()] == [(field,)]


def test_resource_boundary_requires_both_skills() -> None:
    with pytest.raises(ValidationError) as error:
        PackageResources.model_validate({"license_text": "MIT"})
    assert {detail["loc"] for detail in error.value.errors()} == {("run_diagnostics_skill",), ("create_sdk_connector_skill",)}
