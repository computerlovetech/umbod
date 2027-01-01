from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.support.explicit_group_grants import register_group_instance
from tests.support.groups import delete_group
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    CallerSnapshot,
    DeclaredIssuer,
    GroupMembership,
    SubjectIdentity,
)
from umbod.core.group_grants.registry import (
    DEFAULT_IDENTITIES,
    GrantSources,
    GrantTargetNotFound,
    IdentityRegistrations,
    StaleGrantSources,
    configured_identities,
)
from umbod.core.group_grants.sources import resolve_caller_sources, resolve_grant_sources, validate_sources
from umbod.core.identity.user_target import administrator_targets, find_observed_user, user_target_issuer
from umbod.core.identity_directory.models import DirectoryScope, IdentityObservation, new_user
from umbod.core.identity_directory.schema import USER_TABLE, DirectoryKey, UserRecord
from umbod.core.identity_directory.store import DatabaseIdentityDirectory, identity_key
from umbod.core.persistence import Database, PersistenceOperationError, TransactionMode, UpsertCommand

_ISSUER = "https://issuer"
_REGISTRY = configured_identities(_ISSUER).registry
_OBSERVATION = IdentityObservation(
    issuer=_ISSUER, subject=" Alice ", claim="groups", groups=("historical",),
    name="Alice", email="alice@example.test", email_verification="verified", observed_at=datetime.now(UTC),
)


def _snapshot(
    *, issuer: str = _ISSUER, subject: str = _OBSERVATION.subject, allowed: bool = True,
    provenance: AuthenticationProvenance = AuthenticationProvenance.UPSTREAM_VERIFIED,
    groups: tuple[str, ...] = ("current",),
) -> CallerSnapshot:
    return CallerSnapshot(
        caller=CallerContext(
            authentication=provenance,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value=issuer), subject=subject),
        ),
        groups=GroupMembership(group_ids=groups),
        direct_grants_allowed=allowed,
    )


async def _observe(database: Database, issuer: str) -> str:
    directory = DatabaseIdentityDirectory(database)
    await directory.observe(_OBSERVATION.model_copy(update={"issuer": issuer}))
    page = await directory.search_users(DirectoryScope(issuer=issuer, claim="groups", query="", limit=1))
    return page.users[0].user_id


def test_user_registration_requires_an_issuer_and_has_no_login_or_directory() -> None:
    assert configured_identities(" \t") is DEFAULT_IDENTITIES
    assert user_target_issuer(DEFAULT_IDENTITIES.registry) == ""
    identities = configured_identities(_ISSUER)
    user = next(entry for entry in identities.entries if entry.target.kind == "user")
    assert user_target_issuer(identities.registry) == _ISSUER
    assert user.target.policy.administration == "replacement"
    assert user.target.policy.domains == {"connectors", "skills", "filesystem", "tool_exposure"}
    assert not user.target.policy.opt_in
    assert user.target.verify is user.target.directory is user.bearer is None


def test_administrator_gate_filters_only_registered_users_without_changing_caller_sources() -> None:
    caller = _snapshot().caller
    baseline = DEFAULT_IDENTITIES.registry
    assert administrator_targets(caller, _ISSUER, registry=baseline, user_grants_enabled=True) is baseline
    hidden = administrator_targets(caller, _ISSUER, registry=_REGISTRY, user_grants_enabled=False)
    assert hidden.adapters == baseline.adapters
    assert user_target_issuer(_REGISTRY) == _ISSUER
    assert administrator_targets(caller, _ISSUER, registry=_REGISTRY, user_grants_enabled=True) is _REGISTRY


def test_snapshot_transfers_default_to_group_only_without_coercing_scope() -> None:
    legacy = _snapshot(allowed=False).model_dump(mode="json")
    assert set(legacy) == {"caller", "groups"}
    assert not CallerSnapshot.model_validate(legacy).direct_grants_allowed
    assert CallerSnapshot.model_validate_json(_snapshot().model_dump_json()).direct_grants_allowed
    with pytest.raises(ValidationError):
        CallerSnapshot.model_validate({**legacy, "direct_grants_allowed": "true"})


@pytest.mark.asyncio
async def test_runtime_uses_exact_observation_and_current_registered_groups_only(database: Database) -> None:
    current = await register_group_instance(database, "current")
    await register_group_instance(database, "historical")
    target = _REGISTRY.target("user", await _observe(database, _ISSUER))
    await DatabaseIdentityDirectory(database).observe(_OBSERVATION.model_copy(update={"name": "New name"}))
    caller = _snapshot(groups=("current", "missing", "current"))
    async with database.read_session() as session:
        runtime = await resolve_caller_sources(session, caller, registry=_REGISTRY)
        assert runtime == GrantSources(target, (current,))
        assert await resolve_caller_sources(session, _snapshot(groups=()), registry=_REGISTRY) == GrantSources(target, ())
        assert await resolve_grant_sources(session, target, registry=_REGISTRY) == GrantSources(target, ())
        profile = await find_observed_user(session, _ISSUER, target.target_id)
        assert profile is not None and profile.name == "New name"


@pytest.mark.asyncio
async def test_recreation_invalidates_captured_group_instances(database: Database) -> None:
    target = _REGISTRY.target("user", await _observe(database, _ISSUER))
    await register_group_instance(database, "current")
    async with database.read_session() as session:
        captured = await resolve_caller_sources(session, _snapshot(), registry=_REGISTRY)
    assert captured is not None
    await delete_group(database, "current")
    replacement = await register_group_instance(database, "current")
    async with database.read_session() as session:
        with pytest.raises(StaleGrantSources):
            await validate_sources(session, target, captured)
        assert await resolve_caller_sources(session, _snapshot(), registry=_REGISTRY) == GrantSources(target, (replacement,))


@pytest.mark.asyncio
async def test_unknown_and_foreign_users_cannot_be_resolved_by_id(database: Database) -> None:
    await _observe(database, _ISSUER)
    foreign = await _observe(database, _ISSUER + "/")
    async with database.read_session() as session:
        for identifier in (foreign, uuid4().hex, "0" * 32):
            assert await find_observed_user(session, _ISSUER, identifier) is None
            with pytest.raises(GrantTargetNotFound):
                await resolve_grant_sources(session, _REGISTRY.target("user", identifier), registry=_REGISTRY)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [
    pytest.param(_snapshot(allowed=False), id="restricted-same-groups"),
    pytest.param(_snapshot(provenance=AuthenticationProvenance.LOCAL_SIMULATION), id="simulation"),
    pytest.param(_snapshot(provenance=AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED), id="not-upstream"),
    pytest.param(_snapshot(issuer=_ISSUER + "/"), id="foreign-observed"),
    pytest.param(_snapshot(subject="Alice"), id="unobserved-matching-name"),
    pytest.param(_snapshot(subject=" "), id="blank"),
])
async def test_ineligible_snapshot_preserves_group_only_path(database: Database, caller: CallerSnapshot) -> None:
    await _observe(database, _ISSUER)
    await _observe(database, _ISSUER + "/")
    async with database.read_session() as session:
        assert await resolve_caller_sources(session, caller, registry=_REGISTRY) is None


@pytest.mark.asyncio
async def test_a_matching_kind_without_the_issuer_binding_is_not_a_human_registration(database: Database) -> None:
    await _observe(database, _ISSUER)
    group = next(entry for entry in DEFAULT_IDENTITIES.entries if entry.target.kind == "group")
    adapter = _REGISTRY.adapter(_REGISTRY.target("user", uuid4().hex))
    unbound = replace(group, target=replace(adapter, resolve=group.target.resolve))
    registry = IdentityRegistrations((unbound,)).registry
    async with database.read_session() as session:
        assert await resolve_caller_sources(session, _snapshot(), registry=registry) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("updates", "error"), [
    ({"subject": "other"}, PersistenceOperationError),
    ({"issuer": "foreign"}, PersistenceOperationError),
    ({"user_id": "0" * 32}, StaleGrantSources),
])
async def test_inconsistent_observation_is_not_a_group_only_fallback(
    database: Database, updates: dict[str, str], error: type[Exception],
) -> None:
    key = identity_key(_ISSUER, _OBSERVATION.subject)
    record = UserRecord(key=key, issuer=_ISSUER, payload=new_user(_OBSERVATION).model_copy(update=updates))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(USER_TABLE, UpsertCommand(key=DirectoryKey(key=key), row=record))
        with pytest.raises(error) as failure:
            await resolve_caller_sources(session, _snapshot(), registry=_REGISTRY)
        assert _OBSERVATION.email not in str(failure.value)
        assert _OBSERVATION.subject not in str(failure.value)
