from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture(scope="session")
def isolated_connector_store_directory(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("connector-store")


@pytest.fixture
def isolated_connector_store_database(isolated_connector_store_directory: Path) -> Path:
    return isolated_connector_store_directory / f"{uuid4().hex}.sqlite3"
