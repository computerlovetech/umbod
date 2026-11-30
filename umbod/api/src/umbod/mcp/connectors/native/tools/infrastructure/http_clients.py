import json

from pydantic import TypeAdapter

from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.core.connectors.native.tools.runtime_state import ConnectorToolRuntimeState
from umbod.core.network.http import AsyncHttpClient
from umbod.mcp.connectors.native.infrastructure.runtime_state_http import get_optional_runtime_state_body


class HttpConnectorToolRuntimeStateReader:
    def __init__(self, api_base_url: str, client: AsyncHttpClient) -> None:
        self._api_base_url = api_base_url.rstrip("/")
        self._client = client
        self._state_adapter = TypeAdapter(ConnectorToolRuntimeState)

    async def get_runtime_state(self, key: ConnectorToolRef) -> ConnectorToolRuntimeState | None:
        url = f"{self._api_base_url}/system/connectors/{key.connector_id}/tool/{key.operation_name}"
        body = await get_optional_runtime_state_body(self._client, url)
        if body is None:
            return None
        payload = json.loads(body.decode("utf-8"))
        return self._state_adapter.validate_python(
            {
                "key": {
                    "connector_id": payload["connector_id"],
                    "operation_name": payload["operation_name"],
                },
                "status": payload["status"],
            }
        )
