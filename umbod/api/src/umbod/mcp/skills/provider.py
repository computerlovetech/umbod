import logging

from fastmcp import FastMCP
from fastmcp.exceptions import ResourceError
from fastmcp.resources import Resource
from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import get_http_request
from fastmcp.skills import Skill
from fastmcp.skills.provider import SkillCatalogProvider
from fastmcp.utilities.versions import VersionSpec
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from umbod.core.callers import AuthenticationProvenance, GroupMembership
from umbod.core.persistence import (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)
from umbod.core.skills import AuthorizedPublishedSkill, PublishedSkillReader
from umbod.infrastructure import to_extension_skill
from umbod.mcp.auth.caller import authentication_provenance_for_token
from umbod.mcp.auth.membership import GroupMembershipRulesSource, verified_mcp_caller
from umbod.mcp.auth.scoped_token import resolve_mcp_groups
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST, current_request_connector_scope

type ResourceVersion = VersionSpec | None

_logger = logging.getLogger(__name__)


def _catalogue(publications: tuple[AuthorizedPublishedSkill, ...]) -> dict[str, Skill]:
    skills: dict[str, Skill] = {}
    for publication in publications:
        skill = publication.skill
        try:
            skills[f"{publication.source_id}/{skill.name}"] = to_extension_skill(skill)
        except ValueError:
            _logger.warning("Omitting an incompatible published skill from MCP")
    return skills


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

    async def _caller_groups(self) -> GroupMembership:
        try:
            request = get_http_request()
        except RuntimeError:
            return GroupMembership(group_ids=())
        user = request.scope.get("user")
        if (
            current_request_connector_scope()
            or request.scope.get(CONNECTOR_SCOPED_HTTP_REQUEST)
            or not isinstance(user, AuthenticatedUser)
            or not isinstance(user.access_token, AccessToken)
            or authentication_provenance_for_token(self._server.auth, user.access_token)
            is not AuthenticationProvenance.UPSTREAM_VERIFIED
        ):
            return GroupMembership(group_ids=())
        token = user.access_token
        snapshot = verified_mcp_caller(self._server, token)
        if snapshot is not None:
            return snapshot.groups
        return resolve_mcp_groups(await self._memberships.capture(), token)

    async def _get_resource(self, uri: str, version: ResourceVersion) -> Resource | None:
        if not uri.startswith("skill://"):
            return None
        return await super()._get_resource(uri, version)

    async def load_skills(self) -> dict[str, Skill]:
        groups = await self._caller_groups()
        if not groups.group_ids:
            return {}
        try:
            publications = await self._publications.list_for_groups(groups)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            raise ResourceError("Published skills are unavailable") from None
        return _catalogue(publications)
