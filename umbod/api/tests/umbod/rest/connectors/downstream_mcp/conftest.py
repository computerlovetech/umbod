import pytest

from tests.support.fastapi_applications import FastApiTestApplicationFactory
from umbod.rest.connectors import downstream_mcp_router
from umbod.rest.connectors.inventory import router as inventory_router


@pytest.fixture(scope="module")
def downstream_routes(reuse_admin_routes: bool) -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(downstream_mcp_router, inventory_router, reuse_routes=reuse_admin_routes)
