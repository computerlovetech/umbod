import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from socket import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from uvicorn import Server

from umbod.hosting import telemetry_service


@pytest.mark.parametrize("enabled", [False, True])
def test_managed_telemetry_access_logs_follow_lifespan(
    enabled: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    lifecycle: list[str] = []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[dict[str, str]]:
        lifecycle.append("started")
        try:
            yield {"status": "ready"}
        finally:
            lifecycle.append("stopped")

    application = FastAPI(lifespan=lifespan)

    @application.get("/health")
    async def health(request: Request) -> dict[str, str]:
        return {"status": request.state.status}

    settings = SimpleNamespace(runtime=SimpleNamespace(app_name="telemetry", log_level="INFO"))
    monkeypatch.setattr(telemetry_service, "load_server_app_config", Mock(return_value=settings))
    monkeypatch.setattr(telemetry_service, "configure_server_logging", Mock())
    monkeypatch.setattr(telemetry_service, "create_telemetry_app", Mock(return_value=application))
    logger = logging.getLogger("umbod.http.access")
    monkeypatch.setattr(logger, "propagate", True)

    def run(server: Server, *, sockets: list[socket]) -> None:
        server.config.load()
        with TestClient(server.config.loaded_app) as client:
            server.started = True
            assert client.get("/health").json() == {"status": "ready"}

    monkeypatch.setenv("WEB_CONCURRENCY", "1")
    monkeypatch.setattr(Server, "run", run)
    with caplog.at_level(logging.INFO, logger=logger.name):
        telemetry_service.run_telemetry_server(
            host="127.0.0.1", port=0, reload=False, log_level="info", access_log_enabled=enabled,
        )

    assert lifecycle == ["started", "stopped"]
    records = [record for record in caplog.records if record.name == logger.name]
    assert len(records) == int(enabled)
    if enabled:
        assert records[0].structured_attributes["http.route"] == "/health"
