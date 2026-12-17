from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.persistence import PersistenceBusyError
from umbod.core.usage.models import OwnedUsageWindow, UsageSummary
from umbod.core.usage.ports import UsageWindowReader
from umbod.core.usage.store import DatabaseUsageStore
from umbod.rest.activity.mcp import get_mcp_window_reader, router
from umbod.rest.authentication.deps import get_caller_context

PATH = "/mcp/summary"
WINDOW = {"from": "2026-03-01T02:00:00+02:00", "to": "2026-03-02T00:00:00Z"}


def _caller() -> CallerContext:
    return CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(issuer=DeclaredIssuer(value="issuer"), subject="alice"),
    )


@pytest.fixture
def app() -> FastAPI:
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[get_caller_context] = _caller
    return application


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    runtime = create_inmemory_runtime()

    def reader() -> UsageWindowReader:
        return DatabaseUsageStore(runtime.database)

    app.dependency_overrides[get_mcp_window_reader] = reader
    with TestClient(app) as client:
        assert client.portal is not None
        client.portal.call(runtime.readiness.ensure_ready)
        try:
            yield client
        finally:
            client.portal.call(runtime.shutdown)


def test_mcp_summary_returns_utc_dates_and_its_own_as_of(client: TestClient) -> None:
    response = client.get(PATH, params=WINDOW)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"as_of", "summary"}
    assert body["as_of"] == body["summary"]["as_of"]
    assert body["summary"]["range"] == {"start": "2026-03-01", "end": "2026-03-02", "timezone": "UTC"}
    assert len(body["summary"]["daily"]) == 1


@pytest.mark.parametrize("params", [
    {}, {"start": WINDOW["from"], "end": WINDOW["to"]}, {**WINDOW, "from": "2026-03-01"}, {**WINDOW, "from": "2026-03-01T00:00:00"},
    {**WINDOW, "to": "2026-05-30T00:00:00.000001Z"}, {**WINDOW, "to": WINDOW["from"]},
    {**WINDOW, "snapshot": "unused"}, {**WINDOW, "harness": "ignored"}, {**WINDOW, "owner_id": "other"},
])
def test_mcp_summary_rejects_invalid_or_unsupported_queries(client: TestClient, params: dict[str, str]) -> None:
    assert client.get(PATH, params=params).status_code == 422


def test_mcp_summary_rejects_repeated_window_parameters(client: TestClient) -> None:
    assert client.get(PATH, params=[*WINDOW.items(), ("to", WINDOW["to"])]).status_code == 422


def test_mcp_summary_requires_authentication(app: FastAPI, client: TestClient) -> None:
    del app.dependency_overrides[get_caller_context]
    assert client.get(PATH, params=WINDOW).status_code == 401


class BusyReader:
    async def count_window(self, query: OwnedUsageWindow) -> UsageSummary:
        raise PersistenceBusyError("private database diagnostic")


def test_mcp_failure_is_sanitized_and_retryable(app: FastAPI) -> None:
    app.dependency_overrides[get_mcp_window_reader] = BusyReader
    with TestClient(app) as client:
        response = client.get(PATH, params=WINDOW)

    assert response.status_code == 503
    assert response.json() == {"detail": {"reason": "mcp_unavailable", "retryable": True}}
