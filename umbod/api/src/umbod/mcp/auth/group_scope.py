from collections.abc import Mapping
from typing import Annotated, Literal

from fastmcp.server.auth import AccessToken
from pydantic import Field, StringConstraints

from umbod.core.callers import GroupMembership
from umbod.core.callers.membership import GroupMembershipResolver
from umbod.proxies import Model


class AllMcpGroups(Model):
    kind: Literal["all"]


class OneMcpGroup(Model):
    kind: Literal["one"]
    group_id: Annotated[str, StringConstraints(min_length=1)]


McpGroupScope = Annotated[AllMcpGroups | OneMcpGroup, Field(discriminator="kind")]
ALL_MCP_GROUPS = AllMcpGroups(kind="all")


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
    return restrict_group_membership(resolver, token.claims, scope)


def restrict_group_membership(
    resolver: GroupMembershipResolver,
    claims: Mapping[str, object],
    scope: McpGroupScope,
) -> GroupMembership:
    groups = resolver.resolve_verified(claims)
    if isinstance(scope, AllMcpGroups):
        return groups
    return GroupMembership(
        group_ids=tuple(group for group in groups.group_ids if group == scope.group_id)
    )
