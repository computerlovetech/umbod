from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastmcp import Client

from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.umbod.core.permissions.connector_grants.service_target import NonLoginAdapter, ServiceAdapter
from tests.umbod.mcp.connectors.downstream_mcp.provider_support import InMemoryServerClientFactory
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.group_grants.registry import (
    BearerBinding, GrantTargetNotFound, IdentityRegistration, IdentityRegistrations, ManagedCredential,
)
from umbod.core.groups.target import GROUP_IDENTITY
from umbod.core.persistence import PersistenceRuntime, TransactionMode
from umbod.core.skills import SkillRef
from umbod.core.skills.grant_reader import read_skill_refs
from umbod.core.skills.grant_store import SkillGrantDelta
from umbod.hosting.servers.administrator import build_administrator_app
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, verified_managed_credential
from umbod.mcp.context import PublicAppConfig
from umbod.mcp.public_app import build_starlette_app_with_shared_persistence, create_runtime_context

from .application_support import application_settings, new_telemetry, transport
from .test_grants import verified_identity as verified_identity


@pytest.mark.asyncio
async def test_public_oidc_uses_only_injected_recipients_for_auth_and_grants(
    shared_persistence: PersistenceRuntime, tmp_path: Path,
) -> None:
    settings = application_settings(enabled=False)
    settings.endpoints.mcp_base_url = "https://public.example.test"
    settings.mcp.auth_mode = "oidc"
    settings.oidc.issuer_url = "https://issuer.example.test"
    settings.oidc.client_id = "client"
    settings.oidc.client_secret = "secret"
    settings.oauth_storage.directory = str(tmp_path)
    settings.oauth_storage.encryption_key = Fernet.generate_key().decode()
    adapter = NonLoginAdapter()
    service = ServiceAdapter()
    recipient = await service.create(shared_persistence.database, uuid4().hex, ())
    credential = ManagedCredential(recipient, service.credential_id, "umbod:mcp")
    binding = BearerBinding(
        "service", lambda token: token == "service-token", Mock(return_value=AsyncMock(return_value=credential)), False,
    )
    identities = IdentityRegistrations((
        IdentityRegistration(adapter.registration(), None), IdentityRegistration(service.registration(), binding),
    ))
    context = await create_runtime_context(
        PublicAppConfig(settings, None, shared_persistence, new_telemetry(), identities=identities),
        downstream_client_factory=InMemoryServerClientFactory({}),
        ciphers=ConnectorCiphers.from_settings(settings.connector_security),
    )
    auth = context.mcp.auth
    assert isinstance(auth, PublicManagedMultiAuth)
    assert auth.registry is context.registry is identities.registry
    target = await adapter.create(shared_persistence.database, uuid4().hex, ())
    assert context.registry.require_recipient(target, "skills") == adapter.policy
    with pytest.raises(GrantTargetNotFound):
        auth.registry.target("agent", target.target_id)
    assert await auth.verify_token(target.target_id) is None
    token = await auth.verify_token("service-token")
    assert verified_managed_credential(auth, token) == credential


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
@pytest.mark.parametrize("hosting", ["shared", "separate"])
async def test_administrator_deletion_cleans_only_reviewed_custom_recipient_grants(
    shared_persistence: PersistenceRuntime, hosting: Literal["shared", "separate"],
) -> None:
    settings = application_settings()
    settings.oidc.issuer_url = "https://issuer.example.test"
    settings.endpoints.mcp_base_url = "https://public.example.test"
    settings.mcp_administrator.hosting = hosting
    settings.mcp.messaging_transport = "sql"
    telemetry = new_telemetry()
    database = shared_persistence.database
    adapter = NonLoginAdapter()
    identities = IdentityRegistrations((IdentityRegistration(adapter.registration(), None), GROUP_IDENTITY))
    target = await adapter.create(database, uuid4().hex, ())
    source = await configure_skill_source(database)
    other = await configure_skill_source(database)
    deleted = SkillRef(source_id=source.id, name="triage")
    retained = SkillRef(source_id=other.id, name="triage")
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await SkillGrantDelta(frozenset({deleted, retained}), frozenset()).apply(
            session, target, registry=identities.registry,
        )

    if hosting == "shared":
        context = await create_runtime_context(
            PublicAppConfig(settings, None, shared_persistence, telemetry, identities=identities),
            downstream_client_factory=InMemoryServerClientFactory({}),
            ciphers=ConnectorCiphers.from_settings(settings.connector_security),
        )
        app = await build_starlette_app_with_shared_persistence(context)
    else:
        app = await build_administrator_app(
            settings, shared_persistence, telemetry=telemetry, api_base_url="", registry=identities.registry,
        )

    async def approve(*args: object) -> dict[str, bool]:
        return {"value": True}

    async with (
        app.router.lifespan_context(app),
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=approve) as client,
    ):
        result = await client.call_tool("admin_apply", {"request": {
            "operation": "delete_skill_source", "source_id": str(source.id),
            "expected_configuration_version": source.configuration_version,
        }})
        assert result.structured_content["result"]["result"] == {"source_id": str(source.id), "deleted": True}
    async with database.read_session() as session:
        assert await read_skill_refs(session, target, registry=identities.registry) == (retained,)
