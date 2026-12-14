from pathlib import Path

import pytest
from pydantic_monty import MountDir

from umbod_sdk.connectors import _portable_check_result, _portable_tool_result, declaration, http


@pytest.fixture
def sdk_mount(tmp_path: Path) -> MountDir:
    sdk_package = tmp_path / "umbod_sdk"
    connectors_package = sdk_package / "connectors"
    connectors_package.mkdir(parents=True)
    (sdk_package / "__init__.py").touch()
    (connectors_package / "__init__.py").write_text(Path(declaration.__file__).read_text())
    (connectors_package / "http.py").write_text(Path(http.__file__).read_text())
    (connectors_package / "_portable_check_result.py").write_text(Path(_portable_check_result.__file__).read_text())
    (connectors_package / "_portable_tool_result.py").write_text(Path(_portable_tool_result.__file__).read_text())
    return MountDir(host_path=tmp_path, virtual_path="/sdk", mode="read-only")
