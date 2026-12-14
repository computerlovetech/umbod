import asyncio

import anyio
import pytest

from tests.support.portable_https import ControlledNetwork


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> ControlledNetwork:
    network = ControlledNetwork()
    monkeypatch.setattr(anyio, "getaddrinfo", network.resolve)
    monkeypatch.setattr(asyncio, "open_connection", network.connect)
    return network
