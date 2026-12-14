import hashlib
from collections.abc import Mapping
from io import BytesIO
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from umbod.core.harness_plugins.ports import PackageResourceReader
from umbod.core.harness_plugins.rendering import (
    Harness,
    marketplace_name,
    normalize_endpoint,
    render_claude_browser_plugin,
    render_package,
)


class HarnessPackageService:
    def __init__(self, endpoint: str, resources: PackageResourceReader) -> None:
        self.endpoint = normalize_endpoint(endpoint)
        self.marketplace = marketplace_name(self.endpoint)
        self._resources = resources

    def package(self, harness: Harness) -> bytes:
        resources = self._resources.read()
        return _archive(render_package(
            self.endpoint, resources.license_text, harness, resources.run_diagnostics_skill,
            resources.create_portable_connector_skill,
        ))

    def checksum(self, harness: Harness) -> str:
        return hashlib.sha256(self.package(harness)).hexdigest()

    def claude_browser_plugin(self) -> bytes:
        resources = self._resources.read()
        return _archive(render_claude_browser_plugin(
            self.endpoint, resources.license_text, resources.run_diagnostics_skill,
            resources.create_portable_connector_skill,
        ))

    def chatgpt_browser_skill(self) -> bytes:
        resources = self._resources.read()
        return _archive({
            "run-diagnostics/SKILL.md": resources.run_diagnostics_skill,
            "run-diagnostics/LICENSE": resources.license_text,
        })


def _archive(entries: Mapping[str, str]) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_STORED) as archive:
        for name, content in sorted(entries.items()):
            entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content.encode("utf-8"))
    return buffer.getvalue()
