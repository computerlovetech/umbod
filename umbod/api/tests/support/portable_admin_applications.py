from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support.admin_applications import admin_application, admin_runtime
from umbod.portable_runtime import open_admin_portable_runtime
from umbod.rest.connectors.portable.setup_privacy import SetupPrivacyMiddleware
from umbod.rest.settings import APISettings


@asynccontextmanager
async def _portable_runtime(settings: APISettings) -> AsyncIterator[dict[str, object]]:
    async with admin_runtime(settings) as state, open_admin_portable_runtime() as runtime:
        yield {**state, "admin_portable_runtime": runtime}


def portable_admin_application(admin: FastAPI, settings: APISettings) -> FastAPI:
    app = admin_application(admin, settings, runtime=_portable_runtime)
    app.add_middleware(SetupPrivacyMiddleware)
    return app


def set_portable_authoring(client: TestClient, enabled: bool, headers: dict[str, str]) -> None:
    path = "/api/admin/system-settings/portable-connectors"
    current = client.get(path, headers=headers).raise_for_status().json()
    response = client.patch(path, headers=headers, json={
        "expected_revision": current["revision"],
        "operations": [{"operation": "set", "key": "enabled", "value": enabled}],
    })
    assert response.status_code == 200
    setting = next(item for item in response.json()["settings"] if item["key"] == "enabled")
    assert setting["value"] is enabled
