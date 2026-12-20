import os

import pytest


@pytest.fixture
def isolated_operator_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in os.environ:
        if name.startswith("UMBOD_"):
            monkeypatch.delenv(name)
