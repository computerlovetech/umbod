from pathlib import Path
import stat
from zipfile import ZipFile, ZipInfo

import pytest
import yaml

from umbod.infrastructure.sdk_connectors.installed_sources import read_installed_sources
from setup_installed_runtime import build_images_data, materialize


def test_chart_selections_match_real_wheels_and_keep_other_directory_inert(tmp_path: Path) -> None:
    build_images_data(tmp_path)
    for filename, distribution, selected in (
        ("values.yaml", "kind-echo", ["echo"]),
        ("installed-values.yaml", "kind-greeter", ["greeter", "mixed"]),
    ):
        values = yaml.safe_load(Path(__file__).with_name(filename).read_text())
        package, = values["installedConnectors"]["packages"]
        assert package["name"] == distribution
        assert package["directories"] == selected
        relative = Path(package["dist_info"]).relative_to("/opt/umbod-connectors")
        for version in ("A", "B"):
            info = tmp_path.resolve() / version / relative
            sources = read_installed_sources(info)
            assert {item.directory for item in sources} == {*selected, "other"}
            for item in sources:
                trap = info.parent / item.directory / "__init__.py"
                assert trap.read_text().startswith("raise RuntimeError")
    assert (tmp_path / "A/kind-echo/echo/connector.py").read_bytes() == (tmp_path / "B/kind-echo/echo/connector.py").read_bytes()
    for directory in ("greeter", "mixed"):
        first = tmp_path / "A/kind-greeter" / directory
        second = tmp_path / "B/kind-greeter" / directory
        changed = {path.name for path in first.iterdir() if path.read_bytes() != (second / path.name).read_bytes()}
        assert changed == ({"local_greeting.py"} if directory == "greeter" else {"local_greeting.py", "icon.svg"})


@pytest.mark.parametrize(("name", "mode"), [("../escape", stat.S_IFREG), ("link", stat.S_IFLNK)])
def test_materialization_rejects_nonlocal_or_linked_wheel_entries(tmp_path: Path, name: str, mode: int) -> None:
    wheel = tmp_path / "unsafe.whl"
    member = ZipInfo(name)
    member.external_attr = mode << 16
    with ZipFile(wheel, "w") as archive:
        archive.writestr(member, b"outside")

    with pytest.raises(ValueError, match="relative regular files"):
        materialize(wheel, tmp_path / "data")
    assert not (tmp_path / "escape").exists()
    assert not (tmp_path / "data/link").exists()
