import logging
from collections.abc import Iterator

import pytest


@pytest.fixture
def isolated_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    root = logging.getLogger()
    root_level = root.level
    monkeypatch.setattr(root, "handlers", [])
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastmcp", "mcp"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "handlers", list(logger.handlers))
        monkeypatch.setattr(logger, "propagate", logger.propagate)
    for name in ("httpx", "httpx2", "mcp.server.streamable_http_manager"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "level", logger.level)
        monkeypatch.setattr(logger, "filters", list(logger.filters))
    monkeypatch.delenv("UMBOD_LOG_DETAIL_PROFILE", raising=False)
    try:
        yield
    finally:
        root.setLevel(root_level)
