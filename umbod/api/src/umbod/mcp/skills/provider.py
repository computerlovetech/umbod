import logging
from collections.abc import Sequence

from fastmcp import FastMCP
from fastmcp.exceptions import ResourceError
from fastmcp.resources import Resource
from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import fastmcp_request_ctx, get_http_request
from fastmcp.skills import Skill
from fastmcp.skills.provider import SkillCatalogProvider, SkillFileResource, SkillManifestResource
from fastmcp.skills.skill import SkillManifest
from fastmcp.utilities.versions import VersionSpec
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from pydantic import ConfigDict, Field

from umbod.core.callers import AuthenticationProvenance, CallerSnapshot
from umbod.core.group_grants.authorization import InvalidManagedCredential
from umbod.core.group_grants.sources import StaleGrantSources
from umbod.core.persistence import (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)
from umbod.core.skills import AuthorizedPublishedSkill, PublishedSkillReader
from umbod.infrastructure import to_extension_skill
from umbod.mcp.auth.caller import authentication_provenance_for_token, caller_context_from_access_token
from umbod.mcp.auth.group_scope import AllMcpGroups
from umbod.mcp.auth.membership import GroupMembershipRulesSource, verified_grant_context, verified_mcp_caller
from umbod.mcp.auth.scoped_token import mcp_group_scope, resolve_mcp_groups
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST, current_request_connector_scope

type ResourceVersion = VersionSpec | None

_logger = logging.getLogger(__name__)


def _skills_request() -> bool:
    wire = fastmcp_request_ctx.get()
    return (
        wire is not None and wire.request is get_http_request()
        and wire._srctx.method in {"skills/list", "skills/get", "resources/list", "resources/read"}
    )


def _catalogue(publications: tuple[AuthorizedPublishedSkill, ...]) -> dict[str, Skill]:
    skills: dict[str, Skill] = {}
    for publication in publications:
        skill = publication.skill
        try:
            skills[f"{publication.source_id}/{skill.name}"] = to_extension_skill(skill)
        except ValueError:
            _logger.warning("Omitting an incompatible published skill from MCP")
    return skills


class _PublishedFile(SkillFileResource):
    pass


class _PublishedManifest(SkillManifestResource):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    provider: SkillCatalogProvider = Field(exclude=True, repr=False)

    async def read(self) -> str:
        if not isinstance(self.provider, PublishedSkillCatalogProvider):
            raise ResourceError("Published skill is unavailable")
        if not await self.provider.current_manifest(self):
            raise ResourceError("Published skill is unavailable")
        return await super().read()


class PublishedSkillCatalogProvider(SkillCatalogProvider):
    def __init__(
        self,
        server: FastMCP,
        memberships: GroupMembershipRulesSource,
        publications: PublishedSkillReader,
    ) -> None:
        super().__init__()
        self._server = server
        self._memberships = memberships
        self._publications = publications

    def _token(self) -> AccessToken | None:
        try:
            request = get_http_request()
        except RuntimeError:
            return None
        user = request.scope.get("user")
        if (
            current_request_connector_scope()
            or request.scope.get(CONNECTOR_SCOPED_HTTP_REQUEST)
            or not isinstance(user, AuthenticatedUser)
            or not isinstance(user.access_token, AccessToken)
        ):
            return None
        token = user.access_token
        provenance = authentication_provenance_for_token(self._server.auth, token)
        if provenance is AuthenticationProvenance.UPSTREAM_VERIFIED:
            return token
        if _skills_request() and verified_grant_context(self._server, token) is not None:
            return token
        return None

    async def _request_manifests(self) -> dict[str, SkillManifest]:
        if self._token() is None:
            return {}
        return await super()._request_manifests()

    def _owned(self, resource: Resource) -> Resource:
        if type(resource) is SkillFileResource:
            return _PublishedFile(
                provider=self, skill_path=resource.skill_path, file_path=resource.file_path, file=resource.file,
                uri=resource.uri, name=resource.name, description=resource.description, mime_type=resource.mime_type,
            )
        if type(resource) is SkillManifestResource:
            return _PublishedManifest(
                provider=self, manifest=resource.manifest,
                uri=resource.uri, name=resource.name,
                description=resource.description, mime_type=resource.mime_type,
            )
        return resource

    async def _list_resources(self) -> Sequence[Resource]:
        return [self._owned(resource) for resource in await super()._list_resources()]

    async def _get_resource(self, uri: str, version: ResourceVersion) -> Resource | None:
        if not uri.startswith("skill://"):
            return None
        resource = await super()._get_resource(uri, version)
        return self._owned(resource) if resource is not None else None

    async def admits(self, token: AccessToken, component: object) -> bool:
        return (
            (type(component) is _PublishedFile or type(component) is _PublishedManifest)
            and component.provider is self
            and self._token() is token
            and verified_grant_context(self._server, token) is not None
            and await self._matches(component)
        )

    async def _matches(self, resource: SkillFileResource | _PublishedManifest) -> bool:
        expected = await super()._get_resource(str(resource.uri))
        if expected is None or resource.provider is not self or resource.uri != expected.uri:
            return False
        if type(resource) is _PublishedManifest and type(expected) is SkillManifestResource:
            return resource.manifest == expected.manifest
        return (
            type(resource) is _PublishedFile and type(expected) is SkillFileResource
            and resource.skill_path == expected.skill_path and resource.file_path == expected.file_path
            and resource.file == expected.file
        )

    async def current_manifest(self, resource: _PublishedManifest) -> bool:
        if not await self._matches(resource):
            return False
        return any(
            str(resource.uri) == f"skill://{path}/_manifest" and skill.manifest == resource.manifest
            for path, skill in (await self.load_skills()).items()
        )

    async def read_file(self, resource: SkillFileResource) -> bytes:
        if not await self._matches(resource):
            raise ResourceError("Published skill is unavailable")
        skill = (await self.load_skills()).get(resource.skill_path)
        if skill is None or skill.manifest.files.get(resource.file_path) != resource.file:
            raise ResourceError("Published skill is unavailable")
        return skill.files[resource.file_path]

    async def _verified_caller(self, token: AccessToken) -> CallerSnapshot:
        snapshot = verified_mcp_caller(self._server, token)
        if snapshot is not None:
            return snapshot
        return CallerSnapshot(
            caller=caller_context_from_access_token(token, AuthenticationProvenance.UPSTREAM_VERIFIED),
            groups=resolve_mcp_groups(await self._memberships.capture(), token),
            direct_grants_allowed=_skills_request() and isinstance(mcp_group_scope(token), AllMcpGroups),
        )

    async def load_skills(self) -> dict[str, Skill]:
        token = self._token()
        if token is None:
            return {}
        authorization = verified_grant_context(self._server, token)
        try:
            if authorization is not None:
                publications = await self._publications.list_for_credential(authorization.credential)
            elif authentication_provenance_for_token(self._server.auth, token) is AuthenticationProvenance.UPSTREAM_VERIFIED:
                publications = await self._publications.list_for_caller(await self._verified_caller(token))
            else:
                return {}
        except InvalidManagedCredential:
            return {}
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, StaleGrantSources):
            raise ResourceError("Published skills are unavailable") from None
        return _catalogue(publications)
