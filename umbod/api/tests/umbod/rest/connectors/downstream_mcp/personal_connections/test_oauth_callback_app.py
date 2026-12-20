from asyncio import CancelledError
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Never
from unittest.mock import Mock

import pytest
from fastapi import Depends, FastAPI, Request, Response
from httpx2 import ASGITransport, AsyncClient

from umbod.config import AppConfig
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, CorrelatedFailureContext
from umbod.core.signals import Signal, SignalFailureHandler
from umbod.http_metadata import HttpMetadataMiddleware
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_callback import (
    CALLBACK_PATH,
    PersonalOAuthQueryRedactionMiddleware,
)
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_callback_app import create_personal_oauth_callback_app
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_dependencies import get_personal_oauth_callback_service
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_policy import PersonalOAuthPolicy
from umbod.rest.factories import ConnectorApiDependencyFactories

@dataclass(frozen=True)
class CallbackApplication:
    app: FastAPI
    callback: FastAPI
    failures: list[ApplicationFailure]


@pytest.fixture
def callback_application() -> CallbackApplication:
    settings = AppConfig(endpoints={"site_base_url": "https://umbod.example"})
    factories = Mock(spec=ConnectorApiDependencyFactories, settings=settings)
    failures: list[ApplicationFailure] = []
    publisher = Signal[ApplicationFailure](Mock(spec=SignalFailureHandler))
    publisher.connect("test.capture", failures.append)
    callback = create_personal_oauth_callback_app(factories, PersonalOAuthPolicy(enabled=True), publisher)
    app = FastAPI()
    app.add_middleware(PersonalOAuthQueryRedactionMiddleware)
    app.add_middleware(HttpMetadataMiddleware)
    app.mount(CALLBACK_PATH.rsplit("/", 1)[0], callback)
    return CallbackApplication(app, callback, failures)


@pytest.mark.asyncio
async def test_callback_dependency_error_reports_sanitized_failure_and_returns_safe_page(
    callback_application: CallbackApplication,
) -> None:
    async def broken_dependency(request: Request) -> Never:
        assert not request.url.query
        raise RuntimeError("credential-in-exception")

    callback_application.callback.dependency_overrides[get_personal_oauth_callback_service] = broken_dependency
    async with AsyncClient(transport=ASGITransport(app=callback_application.app), base_url="http://testserver") as client:
        response = await client.get(
            CALLBACK_PATH, params={"state": "private-state", "code": "private-code"},
            headers={"traceparent": f"00-{'a' * 32}-{'b' * 16}-01"},
        )

    assert response.status_code == 400
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "location" not in response.headers
    assert 'href="https://umbod.example/dashboard"' in response.text
    event, = callback_application.failures
    assert event.kind is ApplicationFailureKind.PERSONAL_OAUTH
    assert isinstance(event.correlation, CorrelatedFailureContext)
    assert event.correlation.trace_id == "a" * 32
    assert event.correlation.trace_id != response.headers["X-Request-ID"]
    assert event.correlation.span_id not in (None, "b" * 16)
    attributes = dict(event.attributes)
    assert attributes["oauth.reason"] == "unexpected_failure"
    assert attributes["exception.type"] == "RuntimeError"
    for private_value in ("private-state", "private-code", "credential-in-exception"):
        assert private_value not in response.text + event.model_dump_json()


@pytest.mark.asyncio
async def test_rejected_response_with_failing_cleanup_still_returns_hardened_error_page(
    callback_application: CallbackApplication,
) -> None:
    async def failing_cleanup() -> AsyncIterator[None]:
        yield
        raise RuntimeError('private cleanup failure')

    @callback_application.callback.get('/rejected', dependencies=[Depends(failing_cleanup)])
    async def rejected_response() -> Response:
        return Response('private rejected body', status_code=418)

    async with AsyncClient(transport=ASGITransport(app=callback_application.app), base_url='http://testserver') as client:
        response = await client.get(CALLBACK_PATH.rsplit('/', 1)[0] + '/rejected')

    assert response.status_code == 400
    assert response.headers['cache-control'] == 'no-store'
    event, = callback_application.failures
    assert event.kind is ApplicationFailureKind.PERSONAL_OAUTH
    assert 'private' not in response.text + event.model_dump_json()


@pytest.mark.asyncio
async def test_callback_dependency_cancellation_propagates_without_reporting_a_failure(
    callback_application: CallbackApplication,
) -> None:
    async def cancelled_dependency() -> Never:
        raise CancelledError

    callback_application.callback.dependency_overrides[get_personal_oauth_callback_service] = cancelled_dependency
    async with AsyncClient(transport=ASGITransport(app=callback_application.app), base_url="http://testserver") as client:
        with pytest.raises(CancelledError):
            await client.get(CALLBACK_PATH)

    assert not callback_application.failures
