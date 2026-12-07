from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, FastAPI

from umbod.core.diagnostics import ApplicationFailure
from umbod.core.icons import FaviconDiscovery, StrategyFaviconDiscovery
from umbod.core.icons.adapters.http import PublicFaviconHttpClient
from umbod.core.icons.http_models import FaviconHttpPolicy
from umbod.core.icons.web_strategies import HtmlIconStrategy, OriginFaviconStrategy
from umbod.core.network import public_http_connection_pool
from umbod.core.signals import SignalPublisher


def get_icon_application_failures() -> SignalPublisher[ApplicationFailure]:
    raise RuntimeError("Icon discovery diagnostics are not composed")


def install_icon_diagnostics(app: FastAPI, failures: SignalPublisher[ApplicationFailure]) -> None:
    def provide_application_failures() -> SignalPublisher[ApplicationFailure]:
        return failures

    app.dependency_overrides[get_icon_application_failures] = provide_application_failures


async def get_favicon_discovery(
    application_failures: Annotated[SignalPublisher[ApplicationFailure], Depends(get_icon_application_failures)],
) -> AsyncIterator[FaviconDiscovery]:
    async with public_http_connection_pool(max_connections=4) as pool:
        client = PublicFaviconHttpClient(
            pool,
            FaviconHttpPolicy(max_body_bytes=262_144, max_redirects=3, timeout_seconds=1.0),
        )
        yield StrategyFaviconDiscovery(
            batches=((OriginFaviconStrategy(client), HtmlIconStrategy(client)),),
            strategy_timeout_seconds=1.0,
            overall_timeout_seconds=1.5,
            application_failures=application_failures,
        )
