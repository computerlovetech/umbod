from dataclasses import dataclass, replace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.support.explicit_group_grants import (
    ArtifactGrant,
    ArtifactResource,
    artifact_store,
    register_group_instance,
)
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem.activation import filesystem_activation
from umbod.core.group_grants.authorization import InvalidManagedCredential, authorize_in_session
from umbod.core.group_grants.gates import domain_enabled, set_domain_enabled
from umbod.core.group_grants.lifecycle import delete_target_grants_in_session
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import (
    DEFAULT_TARGET_REGISTRY,
    GrantTargetRegistry,
    ManagedCredential,
    TargetPolicy,
    TargetRegistration,
    VerifiedCredential,
)
from umbod.core.group_grants.sources import (
    GrantSources,
    GrantTargetNotFound,
    StaleGrantSources,
    resolve_grant_sources,
)
from umbod.core.persistence import Database, ReadSession, TransactionMode


@dataclass
class _IdentityAdapter:
    kind: str
    policy: TargetPolicy
    sources: GrantSources

    async def resolve(self, session: ReadSession, target: GrantTarget) -> GrantSources:
        return self.sources


class _VerifyingAdapter(_IdentityAdapter):
    async def verify(self, session: ReadSession, credential: ManagedCredential) -> VerifiedCredential:
        return VerifiedCredential(self.sources, NeverExpires.NEVER)


@pytest.mark.asyncio
async def test_only_a_registered_managed_verifier_can_supply_matching_sources(database: Database) -> None:
    group = await register_group_instance(database, "team")
    target = GrantTarget(kind="agent", target_id=uuid4().hex)
    other = GrantTarget(kind="agent", target_id=uuid4().hex)
    policy = DEFAULT_TARGET_REGISTRY.require(target, "skills")
    sources = GrantSources(target, (group,))
    credential = ManagedCredential(target, uuid4().hex, "umbod:mcp")
    adapter = _VerifyingAdapter(target.kind, policy, sources)
    registration = TargetRegistration(target.kind, policy, adapter.resolve, adapter.verify, None)
    registry = GrantTargetRegistry((registration,))
    extended = GrantTargetRegistry(registry.adapters)
    non_login = GrantTargetRegistry((replace(registration, verify=None),))
    async with database.read_session() as session:
        with pytest.raises(InvalidManagedCredential):
            await authorize_in_session(session, credential, registry=non_login)
        context = await authorize_in_session(session, credential, registry=extended)
        assert context.sources == sources
        for invalid_sources in (GrantSources(other, (group,)), GrantSources(target, (), group)):
            adapter.sources = invalid_sources
            with pytest.raises(InvalidManagedCredential):
                await authorize_in_session(session, credential, registry=extended)


def test_registration_preserves_policy_and_rejects_duplicate_or_invalid_kinds() -> None:
    target = GrantTarget(kind="agent", target_id=uuid4().hex)
    policy = TargetPolicy("replacement", frozenset({"skills"}), frozenset())
    adapter = _IdentityAdapter("agent", policy, GrantSources(target, ()))
    registration = TargetRegistration(adapter.kind, adapter.policy, adapter.resolve, None, None)
    registry = GrantTargetRegistry((registration,))
    adapter.policy = TargetPolicy("replacement", frozenset({"filesystem"}), frozenset())
    assert registry.require_recipient(target, "skills") == policy
    with pytest.raises(ValueError, match="Duplicate"):
        GrantTargetRegistry((registration, registration))
    with pytest.raises(ValidationError):
        replace(registration, kind=" Agent")


@pytest.mark.parametrize(
    ("domains", "opt_in", "reason"),
    [
        ({"connectors"}, {"skills"}, "eligible"),
        ({"connectors"}, {"connectors"}, "eligible"),
        ({"tool_exposure"}, set(), "requires connectors"),
        ({"unknown"}, set(), "Invalid permission domains"),
        (set(), set(), "Invalid permission domains"),
    ],
)
def test_invalid_policies_fail_before_use(domains: set[str], opt_in: set[str], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        TargetPolicy("replacement", frozenset(domains), frozenset(opt_in))


def test_group_instance_administration_excludes_other_recipients_verifiers_and_gates() -> None:
    registrations = {adapter.kind: adapter for adapter in DEFAULT_TARGET_REGISTRY.adapters}
    group = registrations["group"]
    agent = registrations["agent"]
    with pytest.raises(ValueError, match="group administration"):
        replace(agent, policy=group.policy)
    with pytest.raises(ValueError, match="group administration"):
        replace(group, policy=agent.policy)
    with pytest.raises(ValueError, match="cannot authenticate"):
        replace(group, verify=agent.verify)
    with pytest.raises(ValueError, match="cannot require opt-in"):
        replace(group.policy, opt_in=frozenset({"skills"}))


@pytest.mark.asyncio
async def test_open_identity_roundtrip_does_not_authorize_unregistered_kind(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    target = GrantTarget(kind="unknown", target_id=group.instance_id)
    grant = ArtifactGrant(
        target=target,
        resource=ArtifactResource(kind="artifact", collection="one", name="item"),
        action="read",
    )
    assert ArtifactGrant.model_validate_json(grant.model_dump_json()) == grant
    with pytest.raises(GrantTargetNotFound):
        DEFAULT_TARGET_REGISTRY.target(target.kind, target.target_id)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        store = artifact_store(session)
        with pytest.raises(GrantTargetNotFound):
            await store.add(grant)
        assert await store.list_for_scope("") == ()


@pytest.mark.asyncio
async def test_source_adapter_cannot_redirect_identity_or_duplicate_memberships(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    target = GrantTarget(kind="agent", target_id=group.instance_id)
    direct = GrantTarget(kind="group", target_id=group.instance_id)
    policy = DEFAULT_TARGET_REGISTRY.require(target, "skills")
    adapter = _IdentityAdapter("agent", policy, GrantSources(target, (group,)))
    registry = GrantTargetRegistry((TargetRegistration(adapter.kind, policy, adapter.resolve, None, None),))
    async with database.read_session() as session:
        for invalid in (
            GrantSources(direct, (), group),
            GrantSources(target, (), group),
            GrantSources(target, (group, group)),
        ):
            adapter.sources = invalid
            with pytest.raises(StaleGrantSources):
                await resolve_grant_sources(session, target, registry=registry)


@pytest.mark.asyncio
async def test_custom_group_resolver_can_reject_a_registered_instance(database: Database) -> None:
    group = await register_group_instance(database, "team")
    target = DEFAULT_TARGET_REGISTRY.target("group", group.instance_id)

    async def reject(session: ReadSession, recipient: GrantTarget) -> GrantSources:
        raise GrantTargetNotFound

    registry = GrantTargetRegistry((replace(DEFAULT_TARGET_REGISTRY.adapter(target), resolve=reject),))
    async with database.read_session() as session:
        with pytest.raises(GrantTargetNotFound):
            await resolve_grant_sources(session, target, registry=registry)


@pytest.mark.asyncio
async def test_custom_group_resolver_cannot_redirect_an_instance_to_another_name(database: Database) -> None:
    group = await register_group_instance(database, "team")
    other = await register_group_instance(database, "other")
    target = DEFAULT_TARGET_REGISTRY.target("group", group.instance_id)
    registration = DEFAULT_TARGET_REGISTRY.adapter(target)
    redirected = group.model_copy(update={"group_id": other.group_id})
    adapter = _IdentityAdapter(target.kind, registration.policy, GrantSources(target, (), redirected))
    registry = GrantTargetRegistry((replace(registration, resolve=adapter.resolve),))
    async with database.read_session() as session:
        with pytest.raises(StaleGrantSources):
            await resolve_grant_sources(session, target, registry=registry)
        adapter.sources = GrantSources(target, (), group)
        assert await resolve_grant_sources(session, target, registry=registry) == adapter.sources


@pytest.mark.asyncio
async def test_cleanup_of_a_registered_recipient_does_not_require_resolvable_memberships(database: Database) -> None:
    target = GrantTarget(kind="worker", target_id=uuid4().hex)
    policy = TargetPolicy("replacement", frozenset({"skills"}), frozenset({"skills"}))
    stale = False

    async def resolve(session: ReadSession, recipient: GrantTarget) -> GrantSources:
        if stale:
            raise StaleGrantSources
        return GrantSources(recipient, ())

    registry = GrantTargetRegistry((TargetRegistration(target.kind, policy, resolve, None, None),))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await set_domain_enabled(session, target, "skills", True, registry=registry)
        assert await domain_enabled(session, target, "skills", registry=registry)
        stale = True
        await delete_target_grants_in_session(session, target, registry=registry)
        assert not await domain_enabled(session, target, "skills", registry=registry)


@pytest.mark.asyncio
async def test_policy_separates_management_eligibility_and_opt_in(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    target = DEFAULT_TARGET_REGISTRY.target("group", group.instance_id)
    agent = DEFAULT_TARGET_REGISTRY.target("agent", group.instance_id)
    with pytest.raises(GrantTargetNotFound):
        DEFAULT_TARGET_REGISTRY.require_recipient(target, "skills")
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await domain_enabled(session, target, "skills", registry=DEFAULT_TARGET_REGISTRY)
        with pytest.raises(ValueError, match="opt-in"):
            await set_domain_enabled(session, target, "skills", False, registry=DEFAULT_TARGET_REGISTRY)
        assert await filesystem_activation(session, agent, registry=DEFAULT_TARGET_REGISTRY) == (False, False)
        for domain in ("unsupported", "filesystem", "filesystem_v2", "filesystem_node_shares_v2"):
            with pytest.raises(GrantTargetNotFound):
                await domain_enabled(session, agent, domain, registry=DEFAULT_TARGET_REGISTRY)
            with pytest.raises(GrantTargetNotFound):
                await set_domain_enabled(session, agent, domain, True, registry=DEFAULT_TARGET_REGISTRY)
        with pytest.raises(GrantTargetNotFound):
            await set_domain_enabled(session, agent, "skills", True, registry=DEFAULT_TARGET_REGISTRY)
