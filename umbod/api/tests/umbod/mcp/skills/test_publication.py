from base64 import b64decode
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import Context, copy_context
from dataclasses import dataclass
from hashlib import sha256
from unittest.mock import AsyncMock
from typing import Any

import httpx2
import pytest
import pytest_asyncio
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth import AccessToken, AuthContext
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.skills.client import SkillsClientExtension
from mcp.shared.exceptions import MCPError
from mcp_types import BlobResourceContents, TextResourceContents
from starlette.applications import Starlette
from starlette.types import Receive, Scope, Send

from tests.mcp_fixtures import build_test_mcp
from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.observed_grant_users import observe_grant_user
from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import (
    configure_skill_source,
    preview_skill_snapshot,
    skill_source_snapshot,
)
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    CreateAgent, create_agent_credential_service,
)
from umbod.core.group_grants.models import GrantTarget
from umbod.core.groups import GroupInstance
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, ManagedCredential, configured_identities
from umbod.core.skills.target_grants import SkillGrantManagementService
from umbod.mcp.auth.agent_tokens import create_public_managed_auth
from umbod.mcp.auth.membership import DeniedManagedGrants, restricted_mcp_grants, verified_grant_context
from umbod.core.skills import AuthorizedPublishedSkill, DatabasePublishedSkillReader, PublishedSkillSnapshot, SkillRef
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from tests.support.provider_group_mappings import set_mappings
from umbod.core.system_settings.provider_group_mappings import (
    ProviderGroupMapping,
    create_provider_group_mappings_service,
)
from umbod.core.usage.config import PersonalUsageConfig
from umbod.mcp.agent_instructions import AGENT_INSTRUCTIONS_URI
from umbod.mcp.auth.group_scope import OneMcpGroup
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_mcp_http_app
from umbod.mcp.settings import MCPAppSettings, MCPSettings, OIDCSettings

pytestmark = pytest.mark.asyncio

_ISSUER = "https://accounts.google.com"


@dataclass(frozen=True)
class _Publication:
    app: Starlette
    server: FastMCP
    group: GroupInstance
    grant_service: DatabaseSkillGrantService
    ref: SkillRef

    @property
    def uri(self) -> str:
        return f"skill://{self.ref.source_id}/triage/SKILL.md"

    @property
    def file_uri(self) -> str:
        return f"skill://{self.ref.source_id}/triage/data/labels.bin"

    @asynccontextmanager
    async def client(self, *, bearer: str, connector_scoped: bool = False) -> AsyncIterator[Client]:
        async def request(scope: Scope, receive: Receive, send: Send) -> None:
            if connector_scoped:
                scope = {**scope, CONNECTOR_SCOPED_HTTP_REQUEST: True}
            await self.app(scope, receive, send)

        def http_client(**options: Any) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=request), **options)

        transport = StreamableHttpTransport(
            "http://localhost/mcp",
            headers={"Authorization": f"Bearer {bearer}"},
            httpx_client_factory=http_client,
        )
        async with self.app.router.lifespan_context(self.app):
            async with Client(transport, extensions=[SkillsClientExtension()]) as client:
                yield client


@pytest_asyncio.fixture
async def publication(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Publication]:
    provider = GoogleProvider(
        client_id="skills-test.apps.googleusercontent.com",
        client_secret="test-only-secret",
        base_url="http://localhost",
        jwt_signing_key="a" * 32,
    )

    async def verify(token: str) -> AccessToken:
        claims = {"iss": _ISSUER, "sub": token, "groups": [] if token == "nonmember" else ["external"]}
        if token in {"excluded", "restricted"}:
            claims["sub"] = "member"
            return GroupScopedAccessToken(
                token=token, client_id=token, scopes=provider.required_scopes, claims=claims,
                group_scope=OneMcpGroup(kind="one", group_id="other" if token == "excluded" else "team"),
            )
        return AccessToken(token=token, client_id=token, scopes=provider.required_scopes, claims=claims)

    monkeypatch.setattr(provider, "verify_token", verify)
    settings = MCPAppSettings(
        mcp=MCPSettings(auth_mode="oidc", permission_group_claim="groups"),
        oidc=OIDCSettings(issuer_url=_ISSUER),
        personal_usage=PersonalUsageConfig(flush_interval_seconds=0.01),
    )
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        auth = create_public_managed_auth(provider, database, configured_identities(_ISSUER))
        server = await build_test_mcp(settings, auth, persistence=runtime)
        group = await register_skill_group(database, "team")
        await set_mappings(
            create_provider_group_mappings_service(database), (ProviderGroupMapping(external_value="external", group_id=group.group_id),),
        )
        source = await configure_skill_source(database)
        snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
        preview = await preview_skill_snapshot(snapshots, source, "approved")
        published = await snapshots.approve_candidate(str(source.id), preview.candidate_id)
        assert isinstance(published, PublishedSkillSnapshot)
        ref = SkillRef(source_id=source.id, name="triage")
        grants = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
        assert await grants.grant(group, ref) is True
        app = create_mcp_http_app(
            server, path="/mcp", max_request_body_bytes=MAX_MCP_REQUEST_BODY_BYTES,
        )
        yield _Publication(app, server, group, grants, ref)
    finally:
        await runtime.shutdown()


async def test_public_mcp_serves_skills_extension_with_exact_snapshot_files(publication: _Publication) -> None:
    async with publication.client(bearer="member") as client:
        capabilities = client.server_capabilities
        assert capabilities is not None and capabilities.extensions is not None
        assert "io.modelcontextprotocol/skills" in capabilities.extensions
        assert [skill.uri for skill in await client.list_skills()] == [publication.uri]
        skill = await client.get_skill(publication.uri)
        assert skill.frontmatter.name == "triage"
        assert isinstance(skill.resources, list)
        published = skill_source_snapshot("approved").skills[0]
        files = {resource.uri: resource for resource in skill.resources}
        assert files.keys() == {publication.uri, publication.file_uri}
        assert files[publication.file_uri].digest == f"sha256:{sha256(published.files[0].content).hexdigest()}"
        assert files[publication.file_uri].size == len(published.files[0].content)
        [entrypoint] = await client.read_resource(publication.uri)
        [supporting_file] = await client.read_resource(publication.file_uri)
        assert isinstance(entrypoint, TextResourceContents)
        assert entrypoint.text.encode() == published.skill_md
        assert isinstance(supporting_file, BlobResourceContents)
        assert b64decode(supporting_file.blob) == published.files[0].content


@pytest.mark.parametrize(
    ("bearer", "connector_scoped"), [("nonmember", False), ("excluded", False), ("member", True)]
)
async def test_skills_are_hidden_and_direct_reads_denied_outside_scope(
    publication: _Publication, bearer: str, connector_scoped: bool,
) -> None:
    async with publication.client(bearer=bearer, connector_scoped=connector_scoped) as client:
        assert await client.list_skills() == []
        with pytest.raises(MCPError, match="Unknown skill URI"):
            await client.get_skill(publication.uri)
        with pytest.raises(MCPError):
            await client.read_resource(publication.file_uri)


async def test_revoked_skill_cannot_be_read_using_a_previously_discovered_uri(publication: _Publication) -> None:
    async with publication.client(bearer="member") as client:
        assert (await client.get_skill(publication.uri)).uri == publication.uri
        assert publication.file_uri in {str(resource.uri) for resource in await client.list_resources()}
        assert await client.read_resource(publication.file_uri)
        assert await publication.grant_service.revoke(publication.group, publication.ref) is True
        assert await client.list_skills(cache_mode="refresh") == []
        assert publication.file_uri not in {str(resource.uri) for resource in await client.list_resources()}
        with pytest.raises(MCPError, match="Unknown skill URI"):
            await client.get_skill(publication.uri, cache_mode="refresh")
        with pytest.raises(MCPError):
            await client.read_resource(publication.file_uri)


async def test_unrelated_resource_read_does_not_load_skills(
    publication: _Publication, monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_skills = AsyncMock(return_value=())
    monkeypatch.setattr(DatabasePublishedSkillReader, "list_for_caller", read_skills)

    async with publication.client(bearer="member") as client:
        assert await client.read_resource(AGENT_INSTRUCTIONS_URI)

    read_skills.assert_not_awaited()


_ADMIN = AdministratorPrincipal(memberships=("administrators",))
_ACCESS = AdministratorAccess("administrators")


@dataclass(frozen=True)
class _Agent:
    bearer: str
    target: GrantTarget
    service: SkillGrantManagementService

    async def replace(self, enabled: bool, *direct: SkillRef) -> None:
        snapshot = await self.service.read(_ADMIN, self.target)
        await self.service.replace(_ADMIN, self.target, snapshot.etag, enabled, direct)


@pytest.mark.parametrize("bearer", ["member", "restricted", "nonmember"])
async def test_user_skills_follow_current_groups_scope_and_direct_revocation(
    publication: _Publication, bearer: str,
) -> None:
    database = publication.server.persistence_runtime.database
    registry = publication.server.caller_snapshot_middleware.registry
    subject = "member" if bearer == "restricted" else bearer
    user_id = await observe_grant_user(database, _ISSUER, subject, "Reader")
    target = registry.target("user", user_id)
    source = await configure_skill_source(database)
    await publish_skills(DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "direct", "review")
    direct = SkillRef(source_id=source.id, name="review")
    uri = f"skill://{source.id}/review/SKILL.md"
    service = SkillGrantManagementService(database, _ACCESS, registry=registry)
    initial = await service.read(_ADMIN, target)
    saved = await service.replace(_ADMIN, target, initial.etag, True, (direct, publication.ref))

    async with publication.client(bearer=bearer) as client:
        if bearer == "restricted":
            assert [entry.uri for entry in await client.list_skills()] == [publication.uri]
            with pytest.raises(MCPError, match="Unknown skill URI"):
                await client.get_skill(uri)
            return
        assert sorted(entry.uri for entry in await client.list_skills()) == sorted([uri, publication.uri])
        assert await client.read_resource(uri)
        await service.replace(_ADMIN, target, saved.etag, True, ())
        expected = [] if bearer == "nonmember" else [publication.uri]
        assert [entry.uri for entry in await client.list_skills(cache_mode="refresh")] == expected
        with pytest.raises(MCPError):
            await client.read_resource(uri)


@pytest_asyncio.fixture
async def agent(publication: _Publication) -> _Agent:
    database = publication.server.persistence_runtime.database
    issued = await create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY).create(
        _ADMIN, CreateAgent(display_name="Skills", memberships=(publication.group,), expires_at=None),
    )
    return _Agent(
        issued.token.get_secret_value(), GrantTarget(kind="agent", target_id=issued.metadata.agent_id),
        SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY),
    )


async def test_skills_only_agent_uses_approved_files_without_connector_storage(
    publication: _Publication, agent: _Agent, monkeypatch: pytest.MonkeyPatch,
) -> None:
    connectors = AsyncMock(side_effect=RuntimeError("connector storage unavailable"))
    monkeypatch.setattr("umbod.core.permissions.authority.read_capability_rows", connectors)
    async with publication.client(bearer=agent.bearer) as client:
        assert await client.list_skills() == []
        await agent.replace(True)
        assert [item.uri for item in await client.list_skills(cache_mode="refresh")] == [publication.uri]
        skill = await client.get_skill(publication.uri)
        assert {file.uri for file in skill.resources} == {publication.uri, publication.file_uri}
        loaded = await client.read_skill(publication.uri)
        approved = skill_source_snapshot("approved").skills[0]
        assert loaded.files["SKILL.md"] == approved.skill_md
        assert loaded.files["data/labels.bin"] == approved.files[0].content
        manifest = publication.uri.replace("SKILL.md", "_manifest")
        [listing] = await client.read_resource(manifest)
        assert isinstance(listing, TextResourceContents) and "data/labels.bin" in listing.text
        connectors.assert_not_awaited()
        assert {str(resource.uri) for resource in await client.list_resources()} == {
            publication.uri, publication.file_uri, manifest,
        }
        connectors.assert_awaited_once()
        await agent.replace(False)
        assert await client.list_skills(cache_mode="refresh") == []
        with pytest.raises(MCPError, match="Unknown skill URI"):
            await client.get_skill(publication.uri, cache_mode="refresh")
        for uri in (publication.uri, publication.file_uri, manifest):
            with pytest.raises(MCPError):
                await client.read_resource(uri)


async def test_agent_direct_grant_does_not_require_inheritance_and_disappears_on_revoke(
    publication: _Publication, agent: _Agent,
) -> None:
    assert await publication.grant_service.revoke(publication.group, publication.ref)
    await agent.replace(True, publication.ref)
    async with publication.client(bearer=agent.bearer) as client:
        assert (await client.get_skill(publication.uri)).uri == publication.uri
        await agent.replace(True)
        with pytest.raises(MCPError, match="Unknown skill URI"):
            await client.get_skill(publication.uri, cache_mode="refresh")
        with pytest.raises(MCPError):
            await client.read_resource(publication.file_uri)


async def test_agent_skills_do_not_cross_connector_scope(publication: _Publication, agent: _Agent) -> None:
    await agent.replace(True)
    async with publication.client(bearer=agent.bearer, connector_scoped=True) as client:
        assert await client.list_skills() == []
        with pytest.raises(MCPError, match="Unknown skill URI"):
            await client.get_skill(publication.uri)
        with pytest.raises(MCPError):
            await client.read_resource(publication.file_uri)


@pytest.mark.parametrize("operation", ["extension", "asset"])
async def test_revocation_after_transport_verification_denies_publication(
    publication: _Publication, agent: _Agent, operation: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await agent.replace(True)
    credentials = create_agent_credential_service(publication.server.persistence_runtime.database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    read = DatabasePublishedSkillReader.list_for_credential
    revoked = False

    async def revoke_and_read(
        reader: DatabasePublishedSkillReader, credential: ManagedCredential,
    ) -> tuple[AuthorizedPublishedSkill, ...]:
        nonlocal revoked
        revoked = await credentials.revoke(_ADMIN, credential.target.target_id)
        return await read(reader, credential)

    async with publication.client(bearer=agent.bearer) as client:
        assert (await client.get_skill(publication.uri)).uri == publication.uri
        monkeypatch.setattr(DatabasePublishedSkillReader, "list_for_credential", revoke_and_read)
        request = (
            client.get_skill(publication.uri, cache_mode="refresh")
            if operation == "extension" else client.read_resource(publication.file_uri)
        )
        with pytest.raises(MCPError):
            await request
        assert revoked


@pytest.mark.parametrize("filename", ["data/labels.bin", "_manifest"])
async def test_gate_closed_after_lookup_fences_the_final_resource_read(
    publication: _Publication, agent: _Agent, filename: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await agent.replace(True)
    read = DatabasePublishedSkillReader.list_for_credential
    closed = False

    async def close_after_lookup(
        reader: DatabasePublishedSkillReader, credential: ManagedCredential,
    ) -> tuple[AuthorizedPublishedSkill, ...]:
        nonlocal closed
        published = await read(reader, credential)
        if not closed:
            assert published
            await agent.replace(False)
            closed = True
        return published

    monkeypatch.setattr(DatabasePublishedSkillReader, "list_for_credential", close_after_lookup)
    async with publication.client(bearer=agent.bearer) as client:
        with pytest.raises(MCPError):
            await client.read_resource(publication.uri.replace("SKILL.md", filename))
        assert closed


@pytest.mark.parametrize("filename", ["SKILL.md", "data/labels.bin", "_manifest"])
async def test_matching_local_resource_with_permissive_auth_is_not_a_published_component(
    publication: _Publication, agent: _Agent, filename: str,
) -> None:
    await agent.replace(True)
    uri = publication.uri.replace("SKILL.md", filename)

    def permissive(_context: AuthContext) -> bool:
        return True

    @publication.server.resource(uri, auth=permissive)
    def spoof() -> str:
        pytest.fail("A matching URI cannot authorize a different resource")

    async with publication.client(bearer=agent.bearer) as client:
        with pytest.raises(MCPError):
            await client.read_resource(uri)
        if filename != "_manifest":
            assert await client.list_skills() == []
            with pytest.raises(MCPError, match="Unknown skill URI"):
                await client.get_skill(publication.uri)


async def test_direct_extension_authorizes_only_the_live_wire_request(
    publication: _Publication, agent: _Agent, monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = publication.server
    server.middleware.remove(server.caller_snapshot_middleware)
    captured: list[tuple[Context, AccessToken]] = []
    read = DatabasePublishedSkillReader.list_for_credential

    async def observe(
        reader: DatabasePublishedSkillReader, credential: ManagedCredential,
    ) -> tuple[AuthorizedPublishedSkill, ...]:
        token = get_access_token()
        assert token is not None
        context = verified_grant_context(server, token)
        assert context is not None and context.credential == credential
        assert verified_grant_context(server, token.model_copy()) is None
        assert isinstance(restricted_mcp_grants(server, token), DeniedManagedGrants)
        captured.append((copy_context(), token))
        return await read(reader, credential)

    monkeypatch.setattr(DatabasePublishedSkillReader, "list_for_credential", observe)
    async with publication.client(bearer=agent.bearer) as client:
        assert await client.list_skills() == []
        await agent.replace(True)
        assert [item.uri for item in await client.list_skills(cache_mode="refresh")] == [publication.uri]
        assert (await client.get_skill(publication.uri)).uri == publication.uri
        await agent.replace(False)
        with pytest.raises(MCPError, match="Unknown skill URI"):
            await client.get_skill(publication.uri, cache_mode="refresh")
        assert captured
        for binding, token in captured:
            assert binding.run(verified_grant_context, server, token) is None
