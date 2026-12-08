from collections.abc import Mapping
from dataclasses import dataclass

import pytest

from umbod.core.callers.membership import (
    GroupMembershipResolver,
    ProviderGroupOverrides,
    ProviderMembershipClaim,
)
from umbod.mcp.auth.group_consent import (
    BoundConsent,
    ConsentApproval,
    ConsentPrompt,
    ConsentRejection,
    GroupConsent,
    PendingGroupConsent,
    parse_group_selection,
)
from umbod.mcp.auth.group_scope import GroupScopePolicy, OneMcpGroup

_ISSUER = "https://identity.test/"
_CLAIMS: Mapping[str, object] = {
    "iss": _ISSUER,
    "groups": ["research-role", "admin-role"],
}
_ADMIN = OneMcpGroup(kind="one", group_id="admin")


@dataclass(frozen=True)
class ConsentCode:
    expires_at: float


@dataclass
class Memberships:
    mappings: Mapping[str, tuple[str, ...]]

    async def capture(self) -> GroupMembershipResolver:
        return GroupMembershipResolver(
            ProviderGroupOverrides(
                ProviderMembershipClaim(_ISSUER, "groups"), self.mappings
            )
        )


class PendingRecords:
    def __init__(self) -> None:
        self._records: dict[str, PendingGroupConsent[ConsentCode]] = {}

    async def get(self, *, key: str) -> PendingGroupConsent[ConsentCode] | None:
        return self._records.get(key)

    async def put(
        self, *, key: str, value: PendingGroupConsent[ConsentCode], ttl: float
    ) -> None:
        self._records[key] = value

    async def delete(self, *, key: str) -> bool:
        return self._records.pop(key, None) is not None


@dataclass
class Clock:
    current: float

    def now(self) -> float:
        return self.current


@dataclass(frozen=True)
class ConsentFixture:
    consent: GroupConsent[ConsentCode]
    memberships: Memberships
    clock: Clock


@pytest.fixture
def flow() -> ConsentFixture:
    memberships = Memberships(
        {"admin-role": ("admin",), "research-role": ("research",)}
    )
    clock = Clock(current=100)
    secrets = iter(("csrf", "handle"))
    consent = GroupConsent(
        PendingRecords(), GroupScopePolicy(memberships), clock.now, secrets.__next__
    )
    return ConsentFixture(consent, memberships, clock)


async def _retire(code: ConsentCode) -> bool:
    return code.expires_at == 120


async def _prompt(flow: ConsentFixture) -> ConsentPrompt[ConsentCode]:
    prompt = await flow.consent.begin(
        ConsentCode(expires_at=120), "client-state", _CLAIMS, _retire
    )
    assert isinstance(prompt, ConsentPrompt)
    return prompt


@pytest.mark.parametrize(
    "selections",
    [
        [],
        [""],
        ["one:"],
        ["one: "],
        ["admin"],
        ["one:admin", "one:admin"],
        ["all", "one:admin"],
        ["one:admin", "all"],
        ["all", "all"],
        [None],
        ["one:admin", 42],
    ],
)
def test_consent_rejects_invalid_group_selection(selections: list[object]) -> None:
    assert parse_group_selection(selections) is ConsentRejection.REJECTED


@pytest.mark.asyncio
async def test_consent_approval_cannot_be_replayed(flow: ConsentFixture) -> None:
    prompt = await _prompt(flow)
    assert prompt.group_ids == ("admin", "research")
    bound = await flow.consent.bind(prompt.binding.handle, prompt.binding.pending.csrf)
    assert isinstance(bound, BoundConsent)

    approved = await flow.consent.approve(bound, _ADMIN, _CLAIMS)
    assert approved == ConsentApproval(_ADMIN, lifetime=20)
    assert (
        await flow.consent.approve(bound, _ADMIN, _CLAIMS) is ConsentRejection.REJECTED
    )


@pytest.mark.asyncio
async def test_consent_rechecks_membership_after_the_prompt_was_shown(
    flow: ConsentFixture,
) -> None:
    prompt = await _prompt(flow)
    flow.memberships.mappings = {"research-role": ("research",)}

    assert (
        await flow.consent.approve(prompt.binding, _ADMIN, _CLAIMS)
        is ConsentRejection.REJECTED
    )


@pytest.mark.asyncio
async def test_consent_cannot_be_approved_after_expiry(flow: ConsentFixture) -> None:
    prompt = await _prompt(flow)
    flow.clock.current = 120

    assert (
        await flow.consent.approve(prompt.binding, _ADMIN, _CLAIMS)
        is ConsentRejection.REJECTED
    )


@pytest.mark.asyncio
async def test_declined_consent_cannot_later_be_approved(flow: ConsentFixture) -> None:
    binding = (await _prompt(flow)).binding

    assert await flow.consent.deny(binding)
    assert (
        await flow.consent.approve(binding, _ADMIN, _CLAIMS)
        is ConsentRejection.REJECTED
    )
