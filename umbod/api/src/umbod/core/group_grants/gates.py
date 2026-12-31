from typing import Literal

from pydantic import JsonValue

from umbod.core.persistence import DatabaseSession, ReadSession

from .models import Grant, GrantAddition, GrantName, GrantResource, GrantTarget
from .registry import GrantTargetRegistry
from .sources import GrantTargetNotFound, resolve_grant_sources
from .store import DatabaseGrantReader, DatabaseGrantStore


class DomainOptInResource(GrantResource):
    kind: Literal["domain_opt_in"]
    domain: GrantName

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {"domain": self.domain}


_DomainOptIn = Grant[DomainOptInResource, Literal["enable"]]


def _marker(target: GrantTarget, domain: GrantName) -> _DomainOptIn:
    return _DomainOptIn(
        target=target,
        resource=DomainOptInResource(kind="domain_opt_in", domain=domain),
        action="enable",
    )


async def explicit_opt_ins(
    session: ReadSession, target: GrantTarget, *, registry: GrantTargetRegistry,
) -> frozenset[GrantName]:
    reader = DatabaseGrantReader(session, "domain_opt_in", _DomainOptIn, registry=registry)
    markers = await reader.list_for_target(target)
    return frozenset(grant.resource.domain for grant in markers if grant.target == target)


def _require_simple_domain(domain: GrantName) -> None:
    if domain not in {"skills", "tool_exposure"}:
        raise GrantTargetNotFound()


async def domain_enabled(
    session: ReadSession,
    target: GrantTarget,
    domain: GrantName,
    *, registry: GrantTargetRegistry,
) -> bool:
    policy = registry.require(target, domain)
    _require_simple_domain(domain)
    if domain not in policy.opt_in:
        return True
    return domain in await explicit_opt_ins(session, target, registry=registry)


async def set_domain_enabled(
    session: DatabaseSession,
    target: GrantTarget,
    domain: GrantName,
    enabled: bool,
    *, registry: GrantTargetRegistry,
) -> None:
    policy = registry.require(target, domain)
    _require_simple_domain(domain)
    if domain not in policy.opt_in:
        raise ValueError("Invalid domain opt-in")
    await set_marker(session, target, domain, enabled, registry=registry)


async def revoke_markers(
    session: DatabaseSession, target: GrantTarget, domains: tuple[GrantName, ...], *, registry: GrantTargetRegistry,
) -> None:
    store = DatabaseGrantStore(session, "domain_opt_in", _DomainOptIn, registry=registry)
    for domain in domains:
        await store.revoke(_marker(target, domain))


async def set_marker(
    session: DatabaseSession, target: GrantTarget, domain: GrantName, enabled: bool, *, registry: GrantTargetRegistry,
) -> None:
    if not isinstance(enabled, bool):
        raise ValueError("Invalid domain opt-in")
    store = DatabaseGrantStore(
        session, "domain_opt_in", _DomainOptIn, registry=registry
    )
    marker = _marker(target, domain)
    if not enabled:
        await resolve_grant_sources(session, target, registry=registry)
        await store.revoke(marker)
    elif await store.add(marker) is GrantAddition.TARGET_NOT_FOUND:
        raise GrantTargetNotFound
