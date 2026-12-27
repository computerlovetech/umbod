import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.support.personal_runtime_cases import RuntimeCase, create_runtime_case_with_cipher, install_authorization
from umbod.core.activation import ActivationStatus
from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import authorize_personal_grant
from umbod.core.connectors.downstream_mcp.personal.tools import PersonalRuntimeUnavailable
from umbod.core.connectors.downstream_mcp.stores.personal.runtime.binding_policy import ProjectedPersonalBinding
from umbod.core.connectors.downstream_mcp.stores.personal.runtime.authorizations import SavedOAuthPersonalBindingPolicy
from umbod.core.permissions.stores.schema import CAPABILITY_PERMISSION_TABLE
from umbod.core.persistence.data_migrations import DATA_MIGRATIONS_TABLE
from tests.umbod.rest.user_catalogue.query_budget_support import CountingDatabase, QueryCounts
from umbod.config import AppConfig
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.models import DiscoveredToolWithoutOutputSchema, OAuthConnectorDefinition, ToolIdentity
from umbod.core.connectors.downstream_mcp.personal.connections import CanonicalPrincipal, PersonalConnectionKey
from umbod.core.connectors.downstream_mcp.personal.tools import PersonalRuntimeAuthorizationQuery, PersonalToolObservation, SavePersonalToolObservation, contract_fingerprint
from umbod.core.connectors.downstream_mcp.personal.tools.activation import PersonalToolReview
from umbod.core.connectors.downstream_mcp.stores import SaveConnectorDefinition, create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.stores.personal.tools.catalogue import import_personal_tool_catalogue
from umbod.core.connectors.downstream_mcp.stores.personal.tools.schema import (
    PERSONAL_TOOL_CATALOGUE_TABLE, PERSONAL_TOOL_OBSERVATION_SUBJECT, PERSONAL_TOOL_OBSERVATION_TABLE,
    PersonalToolObservationRecord, PersonalToolObservationRecordKey,
)
from umbod.core.persistence import AllFields, NoFilter, OrderBy, Query, TransactionMode, Unordered, UpsertCommand
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from tests.persistence_runtime import create_sqlite_runtime, prepared_sqlite_runtime


@pytest.mark.asyncio
async def test_encrypted_personal_tool_observation_updates_survive_runtime_recreation(tmp_path: Path) -> None:
    path = tmp_path / "observations.sqlite"
    secret = "observation-test-key"
    cipher = AuthenticatedTextCipher(secret)
    owner = PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject="owner"), connector_id="personal")
    tool = DiscoveredToolWithoutOutputSchema(
        identity=ToolIdentity(connector_id="personal", downstream_name="read"),
        title="Résumé", description="initial-private-observation-canary",
        input_schema={"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]},
    )
    initial = PersonalToolObservation(
        version=3, key=owner, authorization_revision="auth-1", configuration_revision="config-1",
        inventory_revision="inventory-1", tools=(tool,),
        expires_at=datetime(2026, 1, 1, 12, 30, 1, 123456, tzinfo=timezone.utc),
    )
    updated = initial.model_copy(update={
        "authorization_revision": "auth-2", "configuration_revision": "config-2", "inventory_revision": "inventory-2",
        "tools": (tool.model_copy(update={"description": "updated-private-observation-canary", "input_schema": {"type": "object"}}),),
        "expires_at": initial.expires_at + timedelta(minutes=1),
    })
    neighbor = initial.model_copy(update={
        "key": PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject="other"), connector_id="personal"),
    })
    key = PersonalToolObservationRecordKey(namespace=owner.principal.namespace, subject=owner.principal.subject, connector_id=owner.connector_id)
    neighbor_key = PersonalToolObservationRecordKey(namespace=neighbor.key.principal.namespace, subject=neighbor.key.principal.subject, connector_id=neighbor.key.connector_id)
    initial_record = PersonalToolObservationRecord(**key.model_dump(), document=cipher.encrypt(initial.model_dump_json()))
    updated_record = PersonalToolObservationRecord(**key.model_dump(), document=cipher.encrypt(updated.model_dump_json()))
    neighbor_record = PersonalToolObservationRecord(**neighbor_key.model_dump(), document=cipher.encrypt(neighbor.model_dump_json()))
    runtime = await prepared_sqlite_runtime(path)
    try:
        async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.upsert(PERSONAL_TOOL_OBSERVATION_TABLE, UpsertCommand(key=key, row=initial_record))
            await session.upsert(PERSONAL_TOOL_OBSERVATION_TABLE, UpsertCommand(key=neighbor_key, row=neighbor_record))
        async with runtime.database.read_session() as session:
            assert await session.find_many(PERSONAL_TOOL_OBSERVATION_TABLE, Query(NoFilter(), AllFields(), OrderBy((PERSONAL_TOOL_OBSERVATION_SUBJECT,)))) == (neighbor_record, initial_record)
        async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.upsert(PERSONAL_TOOL_OBSERVATION_TABLE, UpsertCommand(key=key, row=updated_record))
    finally:
        await runtime.shutdown()
    with closing(sqlite3.connect(path)) as connection:
        documents = connection.execute("SELECT document FROM downstream_mcp_personal_tool_observations").fetchall()
    for canary in ("initial-private-observation-canary", "updated-private-observation-canary"):
        assert all(canary not in document for document, in documents)
        assert canary.encode() not in path.read_bytes()
    reopened = await prepared_sqlite_runtime(path)
    try:
        async with reopened.database.read_session() as session:
            restored = await session.find_many(PERSONAL_TOOL_OBSERVATION_TABLE, Query(NoFilter(), AllFields(), OrderBy((PERSONAL_TOOL_OBSERVATION_SUBJECT,))))
        assert restored == (neighbor_record, updated_record)
        reopened_cipher = AuthenticatedTextCipher(secret)
        assert tuple(PersonalToolObservation.model_validate_json(reopened_cipher.decrypt(record.document)) for record in restored) == (neighbor, updated)
    finally:
        await reopened.shutdown()


async def _write_legacy_observation(
    case: RuntimeCase, cipher: AuthenticatedTextCipher, invalidity: str,
) -> PersonalToolObservation:
    tool = DiscoveredToolWithoutOutputSchema(
        identity=ToolIdentity(connector_id="personal", downstream_name="legacy_lookup" if invalidity == "none" else "unverified"),
        title="private-label", description="private-description", input_schema={"type": "object"},
        meta={"tenant": "private-tenant"}, icons=({"src": "https://private.example/icon"},),
    )
    subject = {"missing_projection": "unknown", "ciphertext": "corrupt"}.get(invalidity, "owner")
    owner = case.query.key.model_copy(update={"principal": CanonicalPrincipal(namespace="trusted", subject=subject)})
    observation = PersonalToolObservation(
        version=3, key=owner, authorization_revision="obsolete-authorization",
        configuration_revision="obsolete-configuration" if invalidity == "configuration" else case.grant.configuration_revision,
        inventory_revision="obsolete-inventory", tools=(tool,),
        expires_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
    )
    key = PersonalToolObservationRecordKey(
        namespace="trusted", subject="wrong" if invalidity == "misbound" else subject, connector_id="personal",
    )
    document = "corrupt" if invalidity == "ciphertext" else cipher.encrypt(observation.model_dump_json())
    row = PersonalToolObservationRecord(**key.model_dump(), document=document)
    async with case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(PERSONAL_TOOL_OBSERVATION_TABLE, UpsertCommand(key=key, row=row))
    if invalidity == "endpoint":
        await case.bundle.definitions.save(SaveConnectorDefinition(definition=OAuthConnectorDefinition(
            connector_id="personal", display_name="Personal", authorization_mode="personal",
            endpoint_url="https://different.example/mcp",
        )))
    return observation


async def _seed_legacy_observation(path: Path, cipher: AuthenticatedTextCipher, invalidity: str) -> PersonalToolObservation:
    runtime = await prepared_sqlite_runtime(path)
    try:
        case = await create_runtime_case_with_cipher(runtime.database, cipher)
        if invalidity == "none":
            for skipped in ("missing_projection", "ciphertext", "misbound"):
                await _write_legacy_observation(case, cipher, skipped)
        return await _write_legacy_observation(case, cipher, invalidity)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidity", ["configuration", "missing_projection", "misbound", "ciphertext", "endpoint"])
async def test_import_ignores_unverifiable_observations(tmp_path: Path, invalidity: str) -> None:
    path = tmp_path / "legacy.sqlite"
    cipher = AuthenticatedTextCipher("catalogue-test-secret")
    await _seed_legacy_observation(path, cipher, invalidity)
    runtime = await prepared_sqlite_runtime(path)
    try:
        await import_personal_tool_catalogue(runtime.database, cipher)
        async with runtime.database.read_session() as session:
            assert await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), AllFields(), Unordered())) == ()
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_startup_imports_expired_observations_before_narrower_rediscovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    deployment = tmp_path / "deployment.json"
    deployment.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    path = tmp_path / "legacy.sqlite"
    secret = "catalogue-test-secret"
    cipher = AuthenticatedTextCipher(secret)
    observation = await _seed_legacy_observation(path, cipher, "none")
    settings = AppConfig(
        connector_security={"configuration_secret": secret},
        rest={"metrics_enabled": False},
        admin_authentication={"mode": "jwt", "environment": "development", "required_membership": "admins"},
        personal_connections={"enabled": True, "identity_namespace": "test:trusted"},
    )
    runtime = create_sqlite_runtime(path)
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, [])
    app = create_app_with_dependency_factories(factories)
    catalogue = Query(NoFilter(), AllFields(), Unordered())
    async with app.router.lifespan_context(app):
        async with runtime.database.read_session() as session:
            row, = await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, catalogue)
            marker, = await session.find_many(DATA_MIGRATIONS_TABLE, Query(NoFilter(), AllFields(), Unordered()))
            assert marker.migration_id == "personal_tool_catalogue_v1"
            assert await session.find_many(CAPABILITY_PERMISSION_TABLE, Query(NoFilter(), AllFields(), Unordered())) == ()
        document = cipher.decrypt(row.document)
        assert "legacy_lookup" in document and "legacy_lookup" not in row.document
        assert "resource.example" not in row.model_dump_json()
        for private in ("owner", "private", "obsolete", "expires_at", "issued_at", "access_token"):
            assert private not in document
        await import_personal_tool_catalogue(runtime.database, cipher)
        async with runtime.database.read_session() as session:
            assert await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, catalogue) == (row,)
        stores = await create_downstream_mcp_stores(cipher, runtime.database, oauth_application_encryption_available=True)
        query = PersonalRuntimeAuthorizationQuery(key=observation.key, group_ids=("team",), now=datetime(2026, 1, 1, tzinfo=timezone.utc))
        admission = await stores.personal_tool_access.admit_discovery(query)
        await stores.personal_tool_access.save_observation(SavePersonalToolObservation(
            query=query, binding=admission.binding, expected_inventory_revision=admission.inventory_revision,
            tools=(), expires_at=admission.binding.inventory_expires_at,
        ), lambda: query.now)
        await stores.personal_connections.disconnect(observation.key)

    reopened = await prepared_sqlite_runtime(path)
    try:
        stores = await create_downstream_mcp_stores(cipher, reopened.database, oauth_application_encryption_available=True)
        review = PersonalToolReview(connector_id="personal", namespace="trusted")
        candidate, = (await stores.personal_tool_administration.review(review)).candidates
        assert candidate.available and candidate.fingerprint == contract_fingerprint(observation.tools[0])
        assert candidate.activation_status == ActivationStatus.DISABLED
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_first_import_preserves_existing_encrypted_contract(tmp_path: Path) -> None:
    cipher = AuthenticatedTextCipher("catalogue-test-secret")
    runtime = await prepared_sqlite_runtime(tmp_path / "existing.sqlite")
    try:
        case = await create_runtime_case_with_cipher(runtime.database, cipher)
        observation = await _write_legacy_observation(case, cipher, "none")
        access = case.bundle.personal_tool_access
        admission = await access.admit_discovery(case.query)
        await access.save_observation(SavePersonalToolObservation(
            query=case.query, binding=admission.binding, expected_inventory_revision=admission.inventory_revision,
            tools=observation.tools, expires_at=admission.binding.inventory_expires_at,
        ), lambda: case.query.now)
        async with runtime.database.read_session() as session:
            existing, = await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), AllFields(), Unordered()))

        await import_personal_tool_catalogue(runtime.database, cipher)

        async with runtime.database.read_session() as session:
            assert await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), AllFields(), Unordered())) == (existing,)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", ["empty", "configuration"])
async def test_successful_scan_never_rescans_later_eligible_history(tmp_path: Path, initial: str) -> None:
    path = tmp_path / "legacy.sqlite"
    cipher = AuthenticatedTextCipher("catalogue-test-secret")
    runtime = await prepared_sqlite_runtime(path)
    try:
        case = await create_runtime_case_with_cipher(runtime.database, cipher)
        if initial != "empty":
            await _write_legacy_observation(case, cipher, initial)
        await import_personal_tool_catalogue(runtime.database, cipher)
        async with runtime.database.read_session() as session:
            marker, = await session.find_many(DATA_MIGRATIONS_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        assert marker.migration_id == "personal_tool_catalogue_v1"
        await _write_legacy_observation(case, cipher, "none")
    finally:
        await runtime.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        counts = QueryCounts()
        await import_personal_tool_catalogue(CountingDatabase(reopened.database, counts), cipher)
        assert counts.reads == {DATA_MIGRATIONS_TABLE.name: 1}
        assert not counts.writes
        async with reopened.database.read_session() as session:
            assert await session.find_many(DATA_MIGRATIONS_TABLE, Query(NoFilter(), AllFields(), Unordered())) == (marker,)
            assert await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), AllFields(), Unordered())) == ()
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_reauthorization_at_replacement_endpoint_does_not_reimport_previous_contract(tmp_path: Path) -> None:
    path = tmp_path / "replacement.sqlite"
    cipher = AuthenticatedTextCipher("catalogue-test-secret")
    review = PersonalToolReview(connector_id="personal", namespace="trusted")
    replacement = "https://replacement.example/mcp"
    runtime = await prepared_sqlite_runtime(path)
    try:
        case = await create_runtime_case_with_cipher(runtime.database, cipher)
        observation = await _write_legacy_observation(case, cipher, "none")
        await import_personal_tool_catalogue(runtime.database, cipher)
        original, = (await case.bundle.personal_tool_administration.review(review)).candidates
        assert original.available and original.fingerprint == contract_fingerprint(observation.tools[0])
        async with runtime.database.read_session() as session:
            entry, = await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), AllFields(), Unordered()))

        await case.bundle.definitions.save(SaveConnectorDefinition(definition=OAuthConnectorDefinition(
            connector_id="personal", display_name="Personal", authorization_mode="personal", endpoint_url=replacement,
        )))
        grant = case.grant.model_copy(update={"resource": replacement})
        await install_authorization(case, authorize_personal_grant(grant))
    finally:
        await runtime.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        async with reopened.database.read_session() as session:
            legacy, = await session.find_many(PERSONAL_TOOL_OBSERVATION_TABLE, Query(NoFilter(), AllFields(), Unordered()))
            assert PersonalToolObservation.model_validate_json(cipher.decrypt(legacy.document)) == observation
            binding = await SavedOAuthPersonalBindingPolicy(cipher).read_projected_binding(session, observation.key, case.query.now)
            assert isinstance(binding, ProjectedPersonalBinding)
            assert binding.endpoint_url == replacement and binding.configuration_revision == observation.configuration_revision

        await import_personal_tool_catalogue(reopened.database, cipher)
        stores = await create_downstream_mcp_stores(cipher, reopened.database, oauth_application_encryption_available=True)
        assert (await stores.personal_tool_administration.review(review)).candidates == ()
        async with reopened.database.read_session() as session:
            assert await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), AllFields(), Unordered())) == (entry,)

        admission = await stores.personal_tool_access.admit_discovery(case.query)
        tool = DiscoveredToolWithoutOutputSchema(
            identity=ToolIdentity(connector_id="personal", downstream_name="replacement_lookup"),
            title="Replacement", description="", input_schema={"type": "object"},
        )
        await stores.personal_tool_access.save_observation(SavePersonalToolObservation(
            query=case.query, binding=admission.binding, expected_inventory_revision=admission.inventory_revision,
            tools=(tool,), expires_at=admission.binding.inventory_expires_at,
        ), lambda: case.query.now)
        inventory = await stores.personal_tool_administration.review(review)
        candidate, = inventory.candidates
        assert candidate.available and candidate.fingerprint == contract_fingerprint(tool)
        assert inventory.tools == () and candidate.activation_status == ActivationStatus.DISABLED
        with pytest.raises(PersonalRuntimeUnavailable):
            await stores.personal_tool_access.admit_discovery(case.query.model_copy(update={"group_ids": ("other",)}))
    finally:
        await reopened.shutdown()
