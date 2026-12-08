from collections.abc import Mapping
from enum import Enum, auto
from typing import Annotated, Literal, Protocol

from pydantic import Field, StringConstraints, field_validator

from umbod.core.callers import GroupMembership
from umbod.core.callers.membership import (
    GroupMembershipResolver,
    MembershipRuleAvailability,
    select_group_membership,
)
from umbod.proxies import Model


class AllMcpGroups(Model):
    kind: Literal["all"]


class OneMcpGroup(Model):
    kind: Literal["one"]
    group_id: Annotated[str, StringConstraints(min_length=1)]


class SelectedMcpGroups(Model):
    kind: Literal["selected"]
    group_ids: Annotated[
        tuple[Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"\S")], ...],
        Field(min_length=2, json_schema_extra={"uniqueItems": True}),
    ]

    @field_validator("group_ids")
    @classmethod
    def canonical_group_ids(cls, group_ids: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(group_ids)) != len(group_ids):
            raise ValueError("Selected group IDs must be unique")
        return tuple(sorted(group_ids))


McpGroupScope = Annotated[
    AllMcpGroups | OneMcpGroup | SelectedMcpGroups, Field(discriminator="kind")
]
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
    selected = {scope.group_id} if isinstance(scope, OneMcpGroup) else set(scope.group_ids)
    return select_group_membership(groups, selected)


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
