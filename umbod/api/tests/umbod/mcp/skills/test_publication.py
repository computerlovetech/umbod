from base64 import b64decode
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
from unittest.mock import AsyncMock
from typing import Any

import httpx2
import pytest
import pytest_asyncio
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.skills.client import SkillsClientExtension
from mcp.shared.exceptions import MCPError
from mcp_types import BlobResourceContents, TextResourceContents
from starlette.applications import Starlette
from starlette.types import Receive, Scope, Send

from tests.mcp_fixtures import build_test_mcp
from tests.support.skill_grant_persistence import register_skill_group
from tests.support.skill_snapshot_persistence import (
    configure_skill_source,
    preview_skill_snapshot,
    skill_source_snapshot,
)
from umbod.core.groups import GroupInstance
from umbod.core.skills import DatabasePublishedSkillReader, PublishedSkillSnapshot, SkillRef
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
        if token == "excluded":
            return GroupScopedAccessToken(
                token=token, client_id=token, scopes=provider.required_scopes, claims=claims,
                group_scope=OneMcpGroup(kind="one", group_id="other"),
            )
        return AccessToken(token=token, client_id=token, scopes=provider.required_scopes, claims=claims)

    monkeypatch.setattr(provider, "verify_token", verify)
    settings = MCPAppSettings(
        mcp=MCPSettings(auth_mode="oidc", permission_group_claim="groups"),
        oidc=OIDCSettings(issuer_url=_ISSUER),
        personal_usage=PersonalUsageConfig(flush_interval_seconds=0.01),
    )
    server = await build_test_mcp(settings, provider, connector_registrations=[])
    runtime = server.persistence_runtime
    try:
        database = runtime.database
        group = await register_skill_group(database, "team")
        await set_mappings(
            create_provider_group_mappings_service(database), (ProviderGroupMapping(external_value="external", group_id=group.group_id),),
        )
        source = await configure_skill_source(database)
        snapshots = DatabaseSkillSnapshotStore(database)
        preview = await preview_skill_snapshot(snapshots, source, "approved")
        published = await snapshots.approve_candidate(str(source.id), preview.candidate_id)
        assert isinstance(published, PublishedSkillSnapshot)
        ref = SkillRef(source_id=source.id, name="triage")
        grants = DatabaseSkillGrantService(database)
        assert await grants.grant(group, ref) is True
        app = create_mcp_http_app(
            server, path="/mcp", max_request_body_bytes=MAX_MCP_REQUEST_BODY_BYTES,
        )
        yield _Publication(app, group, grants, ref)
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
    monkeypatch.setattr(DatabasePublishedSkillReader, "list_for_groups", read_skills)

    async with publication.client(bearer="member") as client:
        assert await client.read_resource(AGENT_INSTRUCTIONS_URI)

    read_skills.assert_not_awaited()
