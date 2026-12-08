from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from hmac import compare_digest
from typing import Protocol

from umbod.mcp.auth.group_scope import (
    ALL_MCP_GROUPS,
    GroupScopePolicy,
    GroupScopeStatus,
    McpGroupScope,
    OneMcpGroup,
    SelectedMcpGroups,
)


class ExpiringConsentCode(Protocol):
    @property
    def expires_at(self) -> float: ...


@dataclass(frozen=True)
class PendingGroupConsent[Code: ExpiringConsentCode]:
    code: Code
    csrf: str
    client_state: str


class PendingConsentStore[Code: ExpiringConsentCode](Protocol):
    async def get(self, *, key: str) -> PendingGroupConsent[Code] | None: ...
    async def put(
        self, *, key: str, value: PendingGroupConsent[Code], ttl: float
    ) -> None: ...
    async def delete(self, *, key: str) -> bool: ...


class ConsentRejection(Enum):
    REJECTED = auto()


@dataclass(frozen=True)
class BoundConsent[Code: ExpiringConsentCode]:
    handle: str
    pending: PendingGroupConsent[Code]


@dataclass(frozen=True)
class ConsentPrompt[Code: ExpiringConsentCode]:
    binding: BoundConsent[Code]
    group_ids: tuple[str, ...]
    lifetime: float


@dataclass(frozen=True)
class ConsentApproval:
    scope: McpGroupScope
    lifetime: float


def parse_group_selection(values: Sequence[object]) -> McpGroupScope | ConsentRejection:
    if len(values) == 1 and isinstance(values[0], str) and values[0] == "all":
        return ALL_MCP_GROUPS
    selected: set[str] = set()
    for value in values:
        if not isinstance(value, str) or not value.startswith("one:"):
            return ConsentRejection.REJECTED
        group_id = value.removeprefix("one:")
        if not group_id.strip() or group_id in selected:
            return ConsentRejection.REJECTED
        selected.add(group_id)
    if not selected:
        return ConsentRejection.REJECTED
    if len(selected) == 1:
        return OneMcpGroup(kind="one", group_id=selected.pop())
    return SelectedMcpGroups(kind="selected", group_ids=tuple(selected))


class GroupConsent[Code: ExpiringConsentCode]:
    def __init__(
        self,
        store: PendingConsentStore[Code],
        policy: GroupScopePolicy,
        clock: Callable[[], float],
        new_secret: Callable[[], str],
    ) -> None:
        self._store = store
        self._policy = policy
        self._clock = clock
        self._new_secret = new_secret

    async def begin(
        self,
        code: Code,
        client_state: str,
        verified_claims: Mapping[str, object],
        retire_code: Callable[[Code], Awaitable[bool]],
    ) -> ConsentPrompt[Code] | ConsentRejection:
        if not verified_claims:
            return ConsentRejection.REJECTED
        groups = await self._policy.available_groups(verified_claims)
        pending = PendingGroupConsent(
            code=code, csrf=self._new_secret(), client_state=client_state
        )
        lifetime = code.expires_at - self._clock()
        if lifetime <= 0 or not await retire_code(code):
            return ConsentRejection.REJECTED
        handle = self._new_secret()
        await self._store.put(key=handle, value=pending, ttl=lifetime)
        return ConsentPrompt(BoundConsent(handle, pending), groups.group_ids, lifetime)

    async def bind(
        self, handle: str, csrf: str
    ) -> BoundConsent[Code] | ConsentRejection:
        pending = await self._store.get(key=handle)
        if (
            pending is None
            or pending.code.expires_at <= self._clock()
            or not compare_digest(csrf, pending.csrf)
        ):
            return ConsentRejection.REJECTED
        return BoundConsent(handle, pending)

    async def approve(
        self,
        binding: BoundConsent[Code],
        scope: McpGroupScope,
        verified_claims: Mapping[str, object],
    ) -> ConsentApproval | ConsentRejection:
        if (
            not verified_claims
            or await self._policy.check(verified_claims, scope)
            is not GroupScopeStatus.ALLOWED
        ):
            return ConsentRejection.REJECTED
        lifetime = binding.pending.code.expires_at - self._clock()
        if lifetime <= 0 or not await self._store.delete(key=binding.handle):
            return ConsentRejection.REJECTED
        return ConsentApproval(scope, lifetime)

    async def deny(self, binding: BoundConsent[Code]) -> bool:
        return await self._store.delete(key=binding.handle)
