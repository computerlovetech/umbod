import json
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Request
from starlette.types import Message

from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorUpdater
from umbod.rest.connectors.configuration import save_configuration
from umbod.rest.connectors.downstream_mcp.schemas import BearerConfigurationRequest


@pytest.mark.asyncio
@pytest.mark.parametrize("token", ["", "   ", "**********"])
async def test_save_configuration_rejects_ambiguous_replacement_before_write(token: str) -> None:
    configuration = {"auth_mode": "static_bearer", "endpoint_url": "https://example.test/mcp", "bearer_token": token}

    assert BearerConfigurationRequest.model_validate(configuration).bearer_token == token

    async def receive() -> Message:
        return {"type": "http.request", "body": json.dumps({"configuration": configuration}).encode()}

    request = Request({"type": "http", "headers": [(b"content-type", b"application/json")]}, receive)
    writer = AsyncMock(spec=DownstreamConnectorUpdater)
    with pytest.raises(HTTPException) as rejection:
        await save_configuration("alpha", writer, request)
    assert rejection.value.status_code == 422
    assert rejection.value.detail == {"code": "invalid_configuration_request"}
    writer.configure.assert_not_awaited()
