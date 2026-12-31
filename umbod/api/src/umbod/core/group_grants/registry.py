from dataclasses import dataclass, field

from umbod.core.groups.target import GROUP_IDENTITY
from umbod.core.identity.agent_target import AGENT_IDENTITY
from umbod.core.identity.user_target import user_identity

from .contracts import (
    BearerBinding,
    GrantSources,
    GrantTargetNotFound,
    GrantTargetRegistry,
    IdentityRegistration,
    ManagedCredential,
    StaleGrantSources,
    TargetPolicy,
    TargetRegistration,
    VerifiedCredential,
)

__all__ = [
    "BearerBinding",
    "DEFAULT_IDENTITIES",
    "DEFAULT_TARGET_REGISTRY",
    "GrantSources",
    "GrantTargetNotFound",
    "GrantTargetRegistry",
    "IdentityRegistration",
    "IdentityRegistrations",
    "ManagedCredential",
    "StaleGrantSources",
    "TargetPolicy",
    "TargetRegistration",
    "VerifiedCredential",
    "configured_identities",
    "uses_group_instance_lookup",
]


def uses_group_instance_lookup(registration: TargetRegistration) -> bool:
    return (
        registration.policy.administration == "group_instance"
        and registration.resolve is GROUP_IDENTITY.target.resolve
    )


@dataclass(frozen=True, slots=True)
class IdentityRegistrations:
    entries: tuple[IdentityRegistration, ...]
    registry: GrantTargetRegistry = field(init=False)

    def __post_init__(self) -> None:
        entries = tuple(self.entries)
        sources: set[str] = set()
        for entry in entries:
            if not isinstance(entry, IdentityRegistration):
                raise ValueError("Invalid identity registration")
            bearer = entry.bearer
            if bearer is None:
                continue
            if bearer.source in sources:
                raise ValueError("Duplicate managed bearer source")
            if bearer.legacy_client_id and (
                bearer != AGENT_IDENTITY.bearer or entry.target.kind != AGENT_IDENTITY.target.kind
            ):
                raise ValueError("Invalid legacy client attribution")
            sources.add(bearer.source)
        registry = GrantTargetRegistry(tuple(entry.target for entry in entries))
        object.__setattr__(self, "entries", entries)
        object.__setattr__(self, "registry", registry)

    def reserved(self, token: str) -> bool:
        try:
            return any(
                entry.bearer is not None and entry.bearer.recognizes(token) is not False
                for entry in self.entries
            )
        except Exception:
            return True


DEFAULT_IDENTITIES = IdentityRegistrations((GROUP_IDENTITY, AGENT_IDENTITY))
DEFAULT_TARGET_REGISTRY = DEFAULT_IDENTITIES.registry


def configured_identities(issuer: str) -> IdentityRegistrations:
    if not issuer.strip():
        return DEFAULT_IDENTITIES
    return IdentityRegistrations((*DEFAULT_IDENTITIES.entries, user_identity(issuer)))
