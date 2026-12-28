import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest
from pydantic import ValidationError

from umbod.rest.install import resources
from umbod.rest.install.resources import BundledInstallerSourceReader, BundledPackageResourceReader


def test_bundled_package_resources_match_canonical_skills_and_license() -> None:
    root = Path(__file__).resolve().parents[6]
    skills = root / "skills/integrations"
    bundled = BundledPackageResourceReader().read()
    assert bundled.run_diagnostics_skill.encode() == (skills / "run-diagnostics/SKILL.md").read_bytes()
    assert bundled.create_sdk_connector_skill.encode() == (skills / "create-sdk-connector/SKILL.md").read_bytes()
    assert "umbod://admin/sdk-connectors/authoring" in bundled.create_sdk_connector_skill
    assert bundled.license_text.encode() == (root / "LICENSE").read_bytes()


@pytest.mark.parametrize(
    "content,error,message",
    [
        pytest.param(b"\xff", UnicodeDecodeError, "invalid start byte", id="invalid-utf8"),
        pytest.param(b"", ValidationError, "string_too_short", id="empty"),
        pytest.param(
            ("ø" * 131073).encode("utf-8"),
            ValueError,
            "Installer source exceeds the resource limit",
            id="oversized",
        ),
    ],
)
def test_invalid_or_oversized_resource_is_rejected_before_rendering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
    error: type[ValueError],
    message: str,
) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "install.sh").write_bytes(content)

    def package_directory(package: str) -> Path:
        return tmp_path

    monkeypatch.setattr(resources, "files", package_directory)
    reader = BundledInstallerSourceReader()
    with pytest.raises(error, match=message):
        reader.read("sh")


def test_wheel_contains_exact_canonical_installer_sources(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[4]
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path)],
        cwd=root, capture_output=True, text=True, check=True, timeout=120,
    )
    wheel, = tmp_path.glob("umbod-*.whl")
    with ZipFile(wheel) as archive:
        for kind in ("sh", "ps1"):
            resource = f"umbod/rest/install/assets/install.{kind}"
            assert archive.read(resource) == (root / "src" / resource).read_bytes()
