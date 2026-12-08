from fastmcp.server.auth import AccessToken
from pydantic import Field

from umbod.core.callers import GroupMembership
from umbod.core.callers.membership import GroupMembershipResolver
from umbod.mcp.auth.group_scope import (
    ALL_MCP_GROUPS,
    McpGroupScope,
    restrict_group_membership,
)


class GroupScopedAccessToken(AccessToken):
    group_scope: McpGroupScope = Field(exclude=True, repr=False, frozen=True)


def resolve_mcp_groups(
    resolver: GroupMembershipResolver,
    token: AccessToken,
) -> GroupMembership:
    scope = (
        token.group_scope
        if isinstance(token, GroupScopedAccessToken)
        else ALL_MCP_GROUPS
    )
    return restrict_group_membership(resolver.resolve_verified(token.claims), scope)
