from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from tests.support.portable_inventory import http_inventory
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.portable.drafts import DraftReceipt
from umbod.core.connectors.portable.managed.http_authentication import (
    BearerPortableHttp, HeaderTokenPortableHttp, PortableHttpAuthentication, PortableHttpAuthenticationKey,
    PortableHttpAuthenticationSnapshot, PortableHttpAuthorizationUnavailable, UnauthenticatedPortableHttp,
)
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore, remove_http_in_session
from umbod.core.connectors.portable.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.pinned_source import EffectivePortablePin, PinnedTargets
from umbod.core.connectors.portable.managed.http_binding_store import HTTP_BINDINGS
from umbod.core.connectors.portable.managed.schema import (
    HTTP_BINDING_GENERATIONS, MANAGED_HTTP_AUTHENTICATION_TABLE, MANAGED_HTTP_TARGET_TABLE,
    ManagedHttpAuthenticationRow, ManagedTargetKey,
)
from umbod.core.persistence import AllFields, Database, InsertCommand, NoFilter, PersistenceOperationError, Query, TransactionMode, Unordered

pytestmark = pytest.mark.asyncio

_ORIGIN = "https://issues.example"
_BEARER = BearerPortableHttp(origin=_ORIGIN, authentication_type="bearer", bearer_token=SecretStr("previous-token"))
_NONE = UnauthenticatedPortableHttp(origin=_ORIGIN, authentication_type="none")
_HEADERS = {"key": "X-Key", "account": "X-Account"}
_HEADER_AUTH = HeaderTokenPortableHttp(
    origin=_ORIGIN, authentication_type="header_token",
    header_tokens={"key": SecretStr("key-token"), "account": SecretStr("account-token")},
)
_TARGET = ManagedHttpTargetDeclaration(target_id="issues", description="Read issues")
_MAPPED = _TARGET.model_copy(update={"token_headers": _HEADERS})


@pytest.fixture
def store(catalog_database: Database) -> DatabasePortableHttpAuthenticationStore:
    return DatabasePortableHttpAuthenticationStore(
        catalog_database, AuthenticatedTextCipher("revision-test-key"), bearer_encryption_available=True,
    )


def _scope(revision: UUID, target: ManagedHttpTargetDeclaration) -> PinnedTargets:
    return PinnedTargets(EffectivePortablePin(DraftReceipt(uuid4(), revision, "0" * 64), "test"), http_inventory(target))


async def _seed(
    database: Database, store: DatabasePortableHttpAuthenticationStore, connector: UUID, revision: UUID,
    target: ManagedHttpTargetDeclaration, authentication: PortableHttpAuthentication,
) -> PortableHttpAuthenticationSnapshot:
    key = ManagedTargetKey.for_revision(connector, revision, target.target_id)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await HTTP_BINDINGS.declarations.insert(session, connector, revision, (target,), HTTP_BINDINGS.conflict)
        await store.save_in_session(session, key, authentication, target)
        return await store.read_for_scope(session, connector, _scope(revision, target))


@pytest.mark.parametrize(("target", "authentication"), [(_TARGET, _BEARER), (_TARGET, _NONE), (_MAPPED, _HEADER_AUTH)])
async def test_retention_rebinds_credentials_and_generation_to_new_revision(
    catalog_database: Database, store: DatabasePortableHttpAuthenticationStore,
    target: ManagedHttpTargetDeclaration, authentication: PortableHttpAuthentication,
) -> None:
    connector, original, candidate = uuid4(), uuid4(), uuid4()
    previous = await _seed(catalog_database, store, connector, original, target, authentication)
    updated = target.model_copy(update={"description": "Updated", "token_headers": dict(reversed(target.token_headers.items()))})
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await store.replace_in_session(session, connector, previous, candidate, (updated,), {})

    async with catalog_database.read_session() as session:
        declaration, = await session.find_many(MANAGED_HTTP_TARGET_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        row, = await session.find_many(MANAGED_HTTP_AUTHENTICATION_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        generation, = await session.find_many(HTTP_BINDING_GENERATIONS, Query(NoFilter(), AllFields(), Unordered()))
    assert declaration.description == updated.description
    assert declaration.revision_id == row.revision_id == generation.revision_id == str(candidate)
    assert row.version == generation.generation != str(previous.configured[target.target_id].version)
    assert (row.origin, row.authentication_type) == (_ORIGIN, authentication.authentication_type)
    key = PortableHttpAuthenticationKey(connector, candidate, target.target_id)
    if isinstance(authentication, BearerPortableHttp):
        assert await store.bearer_token_for(key, UUID(row.version)) == authentication.bearer_token
    elif isinstance(authentication, HeaderTokenPortableHttp):
        assert await store.header_tokens_for(key, UUID(row.version), _HEADERS) == authentication.header_tokens
    else:
        assert not row.encrypted_bearer_token


async def test_switch_retains_replaces_and_removes_distinct_bindings_together(
    catalog_database: Database, store: DatabasePortableHttpAuthenticationStore,
) -> None:
    connector, original, candidate = uuid4(), uuid4(), uuid4()
    changed = _TARGET.model_copy(update={"target_id": "changed"})
    removed = _TARGET.model_copy(update={"target_id": "removed"})
    baseline = (_TARGET, changed, removed)
    pin = _scope(original, _TARGET).pin
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await HTTP_BINDINGS.declarations.insert(session, connector, original, baseline, HTTP_BINDINGS.conflict)
        for target in baseline:
            key = ManagedTargetKey.for_revision(connector, original, target.target_id)
            await store.save_in_session(session, key, _BEARER, target)
        previous = await store.read_for_scope(session, connector, PinnedTargets(pin, http_inventory(*baseline)))

    updated = (changed.model_copy(update={"token_headers": _HEADERS}), _TARGET)
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await store.replace_in_session(session, connector, previous, candidate, updated, {"changed": _HEADER_AUTH})

    async with catalog_database.read_session() as session:
        assert not await HTTP_BINDINGS.credentials.for_revision(session, connector, original)
        versions = await HTTP_BINDINGS.revision_generations(session, connector, candidate)
        assert versions.keys() == {"issues", "changed"}
    bearer = PortableHttpAuthenticationKey(connector, candidate, "issues")
    headers = PortableHttpAuthenticationKey(connector, candidate, "changed")
    assert await store.bearer_token_for(bearer, UUID(versions["issues"])) == _BEARER.bearer_token
    assert await store.header_tokens_for(headers, UUID(versions["changed"]), _HEADERS) == _HEADER_AUTH.header_tokens


async def test_removing_a_binding_rotates_only_its_revision_and_preserves_the_declaration(
    catalog_database: Database, store: DatabasePortableHttpAuthenticationStore,
) -> None:
    connector, original, candidate = uuid4(), uuid4(), uuid4()
    key = ManagedTargetKey.for_revision(connector, original, _TARGET.target_id)
    async with catalog_database.read_session() as session:
        assert await HTTP_BINDINGS.generation(session, key) == "initial"
    previous = await _seed(catalog_database, store, connector, original, _TARGET, _BEARER)
    other = await _seed(catalog_database, store, connector, candidate, _TARGET, _NONE)
    version = str(previous.configured[_TARGET.target_id].version)
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await HTTP_BINDINGS.generation(session, key) == version
        await remove_http_in_session(session, key)
    with pytest.raises(PersistenceOperationError):
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await remove_http_in_session(session, key)
    async with catalog_database.read_session() as session:
        revoked = await HTTP_BINDINGS.generation(session, key)
        assert revoked not in ("initial", version)
        assert await HTTP_BINDINGS.revision_generations(session, connector, original) == {_TARGET.target_id: revoked}
        assert await HTTP_BINDINGS.credentials.find(session, key) is None
        assert await HTTP_BINDINGS.revision_generations(session, connector, candidate) == {
            _TARGET.target_id: str(other.configured[_TARGET.target_id].version),
        }
        declarations = await session.find_many(MANAGED_HTTP_TARGET_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        assert {row.revision_id for row in declarations} == {str(original), str(candidate)}


async def test_removal_clears_old_and_historical_candidate_credentials_for_only_this_connector(
    catalog_database: Database, store: DatabasePortableHttpAuthenticationStore,
) -> None:
    connector, other, original, candidate = uuid4(), uuid4(), uuid4(), uuid4()
    previous = await _seed(catalog_database, store, connector, original, _TARGET, _BEARER)
    await _seed(catalog_database, store, connector, candidate, _TARGET, _BEARER)
    await _seed(catalog_database, store, other, original, _TARGET, _BEARER)
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await store.replace_in_session(session, connector, previous, candidate, (), {})
    async with catalog_database.read_session() as session:
        for table in (MANAGED_HTTP_TARGET_TABLE, MANAGED_HTTP_AUTHENTICATION_TABLE, HTTP_BINDING_GENERATIONS):
            remaining, = await session.find_many(table, Query(NoFilter(), AllFields(), Unordered()))
            assert remaining.connector_id == str(other)


@pytest.mark.parametrize("reason", ["missing", "unavailable", "changed"])
async def test_reapplying_a_revision_uses_only_the_newly_approved_replacement(
    catalog_database: Database, store: DatabasePortableHttpAuthenticationStore, reason: str,
) -> None:
    connector, original, candidate = uuid4(), uuid4(), uuid4()
    await _seed(catalog_database, store, connector, candidate, _TARGET, _BEARER)
    if reason == "missing":
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await HTTP_BINDINGS.declarations.insert(session, connector, original, (_TARGET,), HTTP_BINDINGS.conflict)
            previous = await store.read_for_scope(session, connector, _scope(original, _TARGET))
    elif reason == "unavailable":
        old = DatabasePortableHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher("old-key"), bearer_encryption_available=True)
        await _seed(catalog_database, old, connector, original, _TARGET, _BEARER)
        async with catalog_database.read_session() as session:
            previous = await store.read_for_scope(session, connector, _scope(original, _TARGET))
    else:
        previous = await _seed(catalog_database, store, connector, original, _MAPPED, _HEADER_AUTH)
    approved = BearerPortableHttp(origin="https://new.example", authentication_type="bearer", bearer_token=SecretStr("new-token"))
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await store.replace_in_session(session, connector, previous, candidate, (_TARGET,), {"issues": approved})
    async with catalog_database.read_session() as session:
        row, = await session.find_many(MANAGED_HTTP_AUTHENTICATION_TABLE, Query(NoFilter(), AllFields(), Unordered()))
    assert row.origin == approved.origin
    assert await store.bearer_token_for(PortableHttpAuthenticationKey(connector, candidate, "issues"), UUID(row.version)) == approved.bearer_token


@pytest.mark.parametrize(("headers", "replacements"), [
    (_HEADERS, {"issues": _HEADER_AUTH}),
    ({"key": "X-Account", "account": "X-Key"}, {}),
    ({"key": "X-Other"}, {"issues": _HEADER_AUTH}),
    (_HEADERS, {"extra": _NONE}),
])
async def test_inconsistent_replacements_fail_closed(
    catalog_database: Database, store: DatabasePortableHttpAuthenticationStore,
    headers: dict[str, str], replacements: dict[str, PortableHttpAuthentication],
) -> None:
    connector = uuid4()
    previous = await _seed(catalog_database, store, connector, uuid4(), _MAPPED, _HEADER_AUTH)
    candidate = _TARGET.model_copy(update={"token_headers": headers})
    with pytest.raises(PortableHttpAuthorizationUnavailable) as failure:
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await store.replace_in_session(session, connector, previous, uuid4(), (candidate,), replacements)
    assert not str(failure.value)


async def test_insert_collision_rolls_back_deletion_of_the_original_credentials(
    catalog_database: Database, store: DatabasePortableHttpAuthenticationStore,
) -> None:
    connector, original = uuid4(), uuid4()
    previous = await _seed(catalog_database, store, connector, original, _TARGET, _BEARER)
    with pytest.raises(PortableHttpAuthorizationUnavailable):
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await store.replace_in_session(session, connector, previous, uuid4(), (_TARGET, _TARGET), {})
    key = PortableHttpAuthenticationKey(connector, original, "issues")
    assert await store.bearer_token_for(key, previous.configured["issues"].version) == _BEARER.bearer_token


async def test_legacy_default_token_is_rotated_into_the_current_header_set_format(catalog_database: Database) -> None:
    connector, original, candidate, version = uuid4(), uuid4(), uuid4(), uuid4()
    cipher = AuthenticatedTextCipher("legacy-key")
    store = DatabasePortableHttpAuthenticationStore(catalog_database, cipher, bearer_encryption_available=True)
    target = _TARGET.model_copy(update={"token_headers": {"default": "X-Key"}})
    auth = HeaderTokenPortableHttp(origin=_ORIGIN, authentication_type="header_token", header_tokens={"default": SecretStr("legacy-token")})
    legacy = "\n".join(("portable-http-header:X-Key", str(connector), str(original), "issues", _ORIGIN, str(version), "legacy-token"))
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await HTTP_BINDINGS.declarations.insert(session, connector, original, (target,), HTTP_BINDINGS.conflict)
        await session.insert(MANAGED_HTTP_AUTHENTICATION_TABLE, InsertCommand(row=ManagedHttpAuthenticationRow(
            connector_id=str(connector), revision_id=str(original), target_id="issues", origin=_ORIGIN,
            authentication_type="header_token", encrypted_bearer_token=cipher.encrypt(legacy), version=str(version),
        )))
        previous = await store.read_for_scope(session, connector, _scope(original, target))
        await store.replace_in_session(session, connector, previous, candidate, (target,), {})
    async with catalog_database.read_session() as session:
        row, = await session.find_many(MANAGED_HTTP_AUTHENTICATION_TABLE, Query(NoFilter(), AllFields(), Unordered()))
    assert cipher.decrypt(row.encrypted_bearer_token).startswith("portable-http-header-set:v1:")
    key = PortableHttpAuthenticationKey(connector, candidate, "issues")
    assert await store.header_tokens_for(key, UUID(row.version), target.token_headers) == auth.header_tokens
