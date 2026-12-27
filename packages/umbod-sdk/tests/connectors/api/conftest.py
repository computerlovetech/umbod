from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic_monty import MountDir

from umbod_sdk.connectors.sandbox import materialize_portable_sdk


@pytest.fixture
def sdk_mount(tmp_path: Path) -> Iterator[MountDir]:
    materialize_portable_sdk(tmp_path)
    with MountDir(host_path=tmp_path, virtual_path="/sdk", mode="read-only") as mount:
        yield mount
