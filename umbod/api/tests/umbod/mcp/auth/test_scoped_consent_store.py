import pytest
from fastmcp.server.auth.oauth_proxy.models import ClientCode
from key_value.aio.adapters.pydantic import PydanticAdapter
from key_value.aio.stores.memory import MemoryStore

from umbod.mcp.auth.group_consent import PendingGroupConsent
from umbod.mcp.auth.scoped_consent_store import ScopedConsentStore
from umbod.proxies import Model


class PreviousPendingConsent(Model):
    code: ClientCode
    csrf: str
    client_state: str


@pytest.mark.asyncio
async def test_pending_consent_records_remain_compatible_across_versions() -> None:
    storage = MemoryStore()
    previous = PydanticAdapter(
        key_value=storage,
        pydantic_model=PreviousPendingConsent,
        default_collection="umbod-pending-group-consent",
    )
    current = ScopedConsentStore(storage)
    code = ClientCode(
        code="retired-code",
        client_id="client-1",
        redirect_uri="http://127.0.0.1:8080/callback",
        code_challenge="challenge",
        code_challenge_method="S256",
        scopes=["groups"],
        idp_tokens={"access_token": "fixture-token"},
        expires_at=200,
        created_at=100,
    )
    pending = PendingGroupConsent(code, "csrf", "client-state")
    previous_record = PreviousPendingConsent(
        code=code, csrf=pending.csrf, client_state=pending.client_state
    )

    await previous.put(key="issued-before", value=previous_record, ttl=30)
    assert await current.get(key="issued-before") == pending
    await current.put(key="issued-after", value=pending, ttl=30)
    assert await previous.get(key="issued-after") == previous_record
