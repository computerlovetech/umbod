from fastmcp.server.auth.oauth_proxy.models import ClientCode
from key_value.aio.adapters.pydantic import PydanticAdapter
from key_value.aio.protocols import AsyncKeyValue

from umbod.mcp.auth.group_consent import PendingGroupConsent
from umbod.proxies import Model


class StoredGroupConsent(Model):
    code: ClientCode
    csrf: str
    client_state: str


class ScopedConsentStore:
    def __init__(self, storage: AsyncKeyValue) -> None:
        self._records = PydanticAdapter(
            key_value=storage,
            pydantic_model=StoredGroupConsent,
            default_collection="umbod-pending-group-consent",
            raise_on_validation_error=True,
        )

    async def get(self, *, key: str) -> PendingGroupConsent[ClientCode] | None:
        record = await self._records.get(key=key)
        if record is None:
            return None
        return PendingGroupConsent(record.code, record.csrf, record.client_state)

    async def put(
        self, *, key: str, value: PendingGroupConsent[ClientCode], ttl: float
    ) -> None:
        record = StoredGroupConsent(
            code=value.code, csrf=value.csrf, client_state=value.client_state
        )
        await self._records.put(key=key, value=record, ttl=ttl)

    async def delete(self, *, key: str) -> bool:
        return await self._records.delete(key=key)
