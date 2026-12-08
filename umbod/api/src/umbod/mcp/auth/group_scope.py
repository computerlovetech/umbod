from collections.abc import Mapping
from enum import Enum, auto
from typing import Annotated, Literal, Protocol

from pydantic import Field, StringConstraints

from umbod.core.callers import GroupMembership
from umbod.core.callers.membership import (
    GroupMembershipResolver,
    MembershipRuleAvailability,
)
from umbod.proxies import Model


class AllMcpGroups(Model):
    kind: Literal["all"]


class OneMcpGroup(Model):
    kind: Literal["one"]
    group_id: Annotated[str, StringConstraints(min_length=1)]


McpGroupScope = Annotated[AllMcpGroups | OneMcpGroup, Field(discriminator="kind")]
ALL_MCP_GROUPS = AllMcpGroups(kind="all")


class ScopeMembershipSource(Protocol):
    async def capture(self) -> GroupMembershipResolver: ...


class GroupScopeStatus(Enum):
    ALLOWED = auto()
    UNAVAILABLE = auto()
    MEMBERSHIP_LOST = auto()


def restrict_group_membership(
    groups: GroupMembership,
    scope: McpGroupScope,
) -> GroupMembership:
    if isinstance(scope, AllMcpGroups):
        return groups
    return GroupMembership(
        group_ids=tuple(group for group in groups.group_ids if group == scope.group_id)
    )


class GroupScopePolicy:
    def __init__(self, memberships: ScopeMembershipSource) -> None:
        self._memberships = memberships

    async def available_groups(self, claims: Mapping[str, object]) -> GroupMembership:
        return (await self._memberships.capture()).resolve_verified(claims)

    async def check(
        self,
        claims: Mapping[str, object],
        scope: McpGroupScope,
    ) -> GroupScopeStatus:
        if isinstance(scope, AllMcpGroups):
            return GroupScopeStatus.ALLOWED
        rules = await self._memberships.capture()
        if rules.overrides is MembershipRuleAvailability.UNAVAILABLE:
            return GroupScopeStatus.UNAVAILABLE
        groups = restrict_group_membership(rules.resolve_verified(claims), scope)
        return (
            GroupScopeStatus.ALLOWED
            if groups.group_ids
            else GroupScopeStatus.MEMBERSHIP_LOST
        )
