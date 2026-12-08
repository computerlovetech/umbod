from collections.abc import Mapping, Set
from dataclasses import dataclass
from enum import Enum, auto

from .groups import validated_group_claim_values
from .models import GroupMembership


def select_group_membership(groups: GroupMembership, selected: Set[str]) -> GroupMembership:
    group_ids = tuple(sorted(selected)) if selected <= set(groups.group_ids) else ()
    return GroupMembership(group_ids=group_ids)


@dataclass(frozen=True)
class ProviderMembershipClaim:
    issuer: str
    claim: str


@dataclass(frozen=True)
class ProviderGroupOverrides:
    provider_claim: ProviderMembershipClaim
    targets_by_value: Mapping[str, tuple[str, ...]]


class MembershipRuleAvailability(Enum):
    NOT_CONFIGURED = auto()
    UNAVAILABLE = auto()


@dataclass(frozen=True)
class GroupMembershipResolver:
    overrides: ProviderGroupOverrides | MembershipRuleAvailability

    def resolve_verified(self, claims: Mapping[str, object]) -> GroupMembership:
        overrides = self.overrides
        if not isinstance(overrides, ProviderGroupOverrides):
            return GroupMembership(group_ids=())
        selector = overrides.provider_claim
        if claims.get("iss") != selector.issuer:
            return GroupMembership(group_ids=())
        values = validated_group_claim_values(claims.get(selector.claim))
        groups = {target for value in values for target in overrides.targets_by_value.get(value, ())}
        return GroupMembership(group_ids=tuple(sorted(groups)))


UNCONFIGURED_GROUP_MEMBERSHIP = GroupMembershipResolver(MembershipRuleAvailability.NOT_CONFIGURED)
UNAVAILABLE_GROUP_MEMBERSHIP = GroupMembershipResolver(MembershipRuleAvailability.UNAVAILABLE)
