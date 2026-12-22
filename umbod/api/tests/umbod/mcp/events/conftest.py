from functools import partial

import pytest

from tests.umbod.mcp.test_public_group_membership import entra_settings as entra_settings, persistence as persistence
from umbod.config import AppConfig
from umbod.core.persistence import PersistenceRuntime

from .wire import Replica, create_replica


@pytest.fixture
def replica(
    entra_settings: AppConfig, persistence: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch,
) -> Replica:
    return partial(create_replica, entra_settings, persistence, monkeypatch)
