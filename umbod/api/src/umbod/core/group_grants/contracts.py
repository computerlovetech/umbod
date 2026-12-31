from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal, Protocol

from pydantic import SecretStr

from umbod.core.credential_expiry import CredentialExpiry
from umbod.core.groups.models import GroupInstance
from umbod.core.identity import UuidHex
from umbod.core.persistence import Database, ReadSession

from .models import (
    GrantName,
    GrantTarget,
    GroupGrantTarget,
    validate_grant_name,
    validate_grant_target,
)


class GrantTargetNotFound(Exception):
    pass


class StaleGrantSources(Exception):
    pass


@dataclass(frozen=True, slots=True)
class GrantSources:
    target: GrantTarget
    groups: tuple[GroupInstance, ...]
    direct_group: GroupInstance | None = None

    @property
    def direct_target(self) -> GrantTarget:
        return self.target

    @property
    def inherited_targets(self) -> tuple[GrantTarget, ...]:
        return tuple(
            GroupGrantTarget(kind="group", instance_id=group.instance_id)
            for group in self.groups
        )

    @property
    def all_targets(self) -> tuple[GrantTarget, ...]:
        return (self.direct_target, *self.inherited_targets)


@dataclass(frozen=True, slots=True)
class ManagedCredential:
    target: GrantTarget
    credential_id: UuidHex
    audience: str


@dataclass(frozen=True, slots=True)
class VerifiedCredential:
    sources: GrantSources
    expires_at: CredentialExpiry


@dataclass(frozen=True, slots=True)
class TargetPolicy:
    administration: Literal["group_instance", "replacement"]
    domains: frozenset[GrantName]
    opt_in: frozenset[GrantName]
    node_share_control: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.node_share_control, bool):
            raise ValueError("Invalid node share control")
        if self.administration not in ("group_instance", "replacement"):
            raise ValueError("Invalid administration policy")
        if not isinstance(self.domains, frozenset) or not isinstance(self.opt_in, frozenset):
            raise ValueError("Domain policies must be immutable")
        if not self.domains or not self.domains <= {"connectors", "skills", "filesystem", "tool_exposure"}:
            raise ValueError("Invalid permission domains")
        if "tool_exposure" in self.domains and "connectors" not in self.domains:
            raise ValueError("Tool exposure requires connectors")
        if not self.opt_in <= self.domains or "connectors" in self.opt_in:
            raise ValueError("Opt-in requires an eligible domain")
        if self.administration == "group_instance" and self.opt_in:
            raise ValueError("Groups cannot require opt-in")


@dataclass(frozen=True, slots=True)
class DirectoryEntry:
    target: GrantTarget
    label: str


class TargetDirectory(Protocol):
    async def search(self, query: str, limit: int) -> tuple[DirectoryEntry, ...]: ...

    async def lookup(self, target_ids: frozenset[str]) -> tuple[DirectoryEntry, ...]: ...


@dataclass(frozen=True, slots=True)
class TargetRegistration:
    kind: GrantName
    policy: TargetPolicy
    resolve: Callable[[ReadSession, GrantTarget], Awaitable[GrantSources]]
    verify: Callable[[ReadSession, ManagedCredential], Awaitable[VerifiedCredential]] | None
    directory: Callable[[ReadSession], TargetDirectory] | None

    def __post_init__(self) -> None:
        validate_grant_name(self.kind)
        if not isinstance(self.policy, TargetPolicy):
            raise ValueError("Invalid target policy")
        if (self.kind == "group") != (self.policy.administration == "group_instance"):
            raise ValueError("Invalid group administration")
        if not callable(self.resolve) or (self.verify is not None and not callable(self.verify)):
            raise ValueError("Invalid target resolver or verifier")
        if self.directory is not None and not callable(self.directory):
            raise ValueError("Invalid target directory")
        if self.kind == "group" and self.verify is not None:
            raise ValueError("Groups cannot authenticate")


@dataclass(frozen=True, slots=True)
class GrantTargetRegistry:
    adapters: tuple[TargetRegistration, ...]
    _lookup: Mapping[GrantName, TargetRegistration] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        adapters = tuple(self.adapters)
        if not all(isinstance(adapter, TargetRegistration) for adapter in adapters):
            raise ValueError("Expected explicit target registrations")
        lookup = {adapter.kind: adapter for adapter in adapters}
        if len(lookup) != len(adapters):
            raise ValueError("Duplicate grant target kind")
        object.__setattr__(self, "adapters", adapters)
        object.__setattr__(self, "_lookup", MappingProxyType(lookup))

    def target(self, kind: str, target_id: str) -> GrantTarget:
        target = GrantTarget(kind=kind, target_id=target_id)
        self.adapter(target)
        return target

    def adapter(self, target: GrantTarget) -> TargetRegistration:
        kind = validate_grant_target(target).kind
        try:
            return self._lookup[kind]
        except KeyError:
            raise GrantTargetNotFound from None

    def require(self, target: GrantTarget, domain: GrantName) -> TargetPolicy:
        policy = self.adapter(target).policy
        if domain not in policy.domains:
            raise GrantTargetNotFound
        return policy

    def require_recipient(self, target: GrantTarget, domain: GrantName) -> TargetPolicy:
        policy = self.require(target, domain)
        if policy.administration != "replacement":
            raise GrantTargetNotFound
        return policy


type BearerVerifier = Callable[[SecretStr], Awaitable[ManagedCredential | None]]


@dataclass(frozen=True, slots=True)
class BearerBinding:
    source: str
    recognizes: Callable[[str], bool]
    verifier_factory: Callable[[Database, GrantTargetRegistry], BearerVerifier]
    legacy_client_id: bool

    def __post_init__(self) -> None:
        if (
            not isinstance(self.source, str)
            or not self.source.isprintable()
            or not self.source
            or any(char.isspace() for char in self.source)
            or self.source == "umbod-public-oauth"
        ):
            raise ValueError("Invalid managed bearer source")
        if not callable(self.recognizes) or not callable(self.verifier_factory):
            raise ValueError("Invalid bearer binding")
        if not isinstance(self.legacy_client_id, bool):
            raise ValueError("Invalid legacy client attribution")


@dataclass(frozen=True, slots=True)
class IdentityRegistration:
    target: TargetRegistration
    bearer: BearerBinding | None

    def __post_init__(self) -> None:
        if not isinstance(self.target, TargetRegistration):
            raise ValueError("Invalid identity target")
        if self.bearer is not None and (
            not isinstance(self.bearer, BearerBinding) or self.target.verify is None
        ):
            raise ValueError("Bearer binding requires a target verifier")
