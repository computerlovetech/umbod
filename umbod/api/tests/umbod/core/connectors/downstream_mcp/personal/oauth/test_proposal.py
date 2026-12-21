from asyncio import CancelledError
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from pydantic import ValidationError

from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import DynamicConfidentialOAuthClient
from umbod.core.connectors.downstream_mcp.personal.oauth.hints import discover_personal_hint
from umbod.core.connectors.downstream_mcp.personal.oauth.metadata import (
    DiscoverPersonalOAuthMetadata,
    DiscoveredPersonalOAuthMetadata,
    PersonalOAuthMetadataProvider,
    PersonalOAuthMetadataResult,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.proposal import ManualHint, PersonalOAuthPrefill, PersonalOAuthProposal
from umbod.core.persistence import PydanticJsonCodec


ENDPOINT = "https://tools.example/mcp"
ISSUER = "https://login.example"


def test_omitted_and_cleared_scopes_remain_distinct_in_fingerprints() -> None:
    assert PersonalOAuthPrefill().model_dump(mode="json", exclude_defaults=True) == {}
    cleared = PersonalOAuthPrefill.model_validate({"requested_scopes": []})
    assert cleared.model_dump(mode="json", exclude_defaults=True) == {"requested_scopes": []}


@pytest.mark.parametrize("prefill", [
    {"requested_scopes": None},
    {"client": {"kind": "dynamic_public", "token_endpoint_auth_method": "client_secret_post"}},
    {"client": {"kind": "preconfigured_confidential", "client_id": "sensitive-value"}},
    {"client": {"kind": "dynamic_confidential", "approved_issuers": ["https://127.0.0.1/sensitive-value"]}},
])
def test_invalid_prefill_is_rejected_privately(prefill: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as error:
        PersonalOAuthPrefill.model_validate(prefill)
    assert "sensitive-value" not in str(error.value)


class AdvisoryProvider:
    def __init__(self, outcome: PersonalOAuthMetadataResult | BaseException) -> None:
        self.outcome = outcome
        self.commands: list[DiscoverPersonalOAuthMetadata] = []

    @asynccontextmanager
    async def open(self, *, require_public_ip: bool) -> AsyncIterator[PersonalOAuthMetadataProvider]:
        assert require_public_ip
        yield self

    async def discover(self, command: DiscoverPersonalOAuthMetadata) -> PersonalOAuthMetadataResult:
        self.commands.append(command)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def install_provider(monkeypatch: pytest.MonkeyPatch, outcome: PersonalOAuthMetadataResult | BaseException) -> AdvisoryProvider:
    provider = AdvisoryProvider(outcome)
    monkeypatch.setattr(
        "umbod.core.connectors.downstream_mcp.adapters.personal_oauth.factory.configured_personal_oauth_metadata_provider",
        provider.open,
    )
    return provider


@pytest.mark.asyncio
async def test_advisory_discovery_keeps_supported_methods_without_granting_issuer_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = install_provider(monkeypatch, DiscoveredPersonalOAuthMetadata(
        endpoint_url=ENDPOINT, issuer_url=ISSUER, available_scopes=("read",), scope_source="resource",
        automatic_registration="available",
        automatic_client=DynamicConfidentialOAuthClient(approved_issuers=(ISSUER,), token_endpoint_auth_method="client_secret_basic"),
        token_endpoint_auth_methods=("client_secret_post", "provider-instructions", "client_secret_basic"),
    ))
    hint = await discover_personal_hint(ENDPOINT, require_public_ip=True)
    assert [command.model_dump() for command in provider.commands] == [{"endpoint_url": ENDPOINT, "issuer_selection": {"kind": "automatic"}}]
    proposal = PersonalOAuthProposal(prefill=PersonalOAuthPrefill(), metadata=hint)
    codec = PydanticJsonCodec(PersonalOAuthProposal)
    stored = codec.decode(codec.encode(proposal))
    assert stored.metadata.kind == "discovered"
    assert stored.metadata.token_endpoint_auth_methods == ("client_secret_basic", "client_secret_post")
    assert stored.metadata.automatic_client.model_dump() == {"kind": "dynamic_confidential", "token_endpoint_auth_method": "client_secret_basic"}


@pytest.mark.asyncio
async def test_timeout_is_manual_but_task_cancellation_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = install_provider(monkeypatch, TimeoutError("sensitive-value"))
    assert await discover_personal_hint(ENDPOINT, require_public_ip=True) == ManualHint(reason="unavailable")
    provider.outcome = CancelledError()
    with pytest.raises(CancelledError):
        await discover_personal_hint(ENDPOINT, require_public_ip=True)
