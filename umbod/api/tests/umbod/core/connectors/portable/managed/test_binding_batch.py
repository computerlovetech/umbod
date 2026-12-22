from dataclasses import replace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import SecretStr, ValidationError
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.support.portable_inventory import http_inventory
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.configuration_submission import ConfigurationInvalid
from umbod.core.connectors.portable.draft_validation.models import PortableToolDescription
from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, PortableConnectorDrafts
from umbod.core.connectors.portable.managed.binding_batch import (
    BindingBatch, BindingBatchMismatch, BindingBatchService, BindingBatchUnavailable, PreparedBindingBatch,
)
from umbod.core.connectors.portable.managed.catalog_models import SavedConfiguration, StaleConfiguration
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore, KeepSettings
from umbod.core.connectors.portable.managed.configuration import RejectedSettings
from umbod.core.connectors.portable.managed.http_authentication import (
    BearerPortableHttp, HeaderTokenPortableHttp, OAuth2PortableHttp, PortableHttpAuthentication, PortableHttpAuthenticationKey,
)
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore, remove_http_in_session
from umbod.core.connectors.portable.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, PortableConnectorSubmission
from umbod.core.connectors.portable.managed.schema import ManagedTargetKey
from umbod.core.connectors.portable.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.portable.managed.target_binding_store import RemoveBinding
from umbod.core.persistence import Database, TransactionMode

pytestmark = pytest.mark.asyncio

_ORIGIN = "https://private.example"
_BEARER = BearerPortableHttp(origin=_ORIGIN, authentication_type="bearer", bearer_token=SecretStr("private-bearer"))
_HEADER = HeaderTokenPortableHttp(
    origin=_ORIGIN, authentication_type="header_token", header_tokens={"first": SecretStr("private-one"), "last": SecretStr("private-two")},
)
_OAUTH = OAuth2PortableHttp(
    origin=_ORIGIN, authentication_type="oauth2", token_endpoint="https://private.example/token", scopes=["read", "write"],
    client_id="private-client", client_secret=SecretStr("private-secret"),
)
_KEY = "private-review-key"
_INTERACTION = uuid4()


@pytest.fixture
def store(catalog_database: Database) -> DatabasePortableHttpAuthenticationStore:
    return DatabasePortableHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher("test"), bearer_encryption_available=True)


@pytest_asyncio.fixture
async def command(catalog_database: Database, store: DatabasePortableHttpAuthenticationStore) -> BindingBatch:
    author = DraftAuthor("issuer", "subject")
    draft = await PortableConnectorDrafts(DatabaseDraftStore(catalog_database)).create(AdministratorDraftAuthor(author), "source")
    targets = http_inventory(
        *(ManagedHttpTargetDeclaration(target_id=name, description=name) for name in ("old", "bearer", "oauth")),
        ManagedHttpTargetDeclaration(target_id="header", description="headers", token_headers={"first": "X-First", "last": "X-Last"}),
    )
    snapshot = InactiveConnectorSnapshot(
        "probe", "Probe", "Test", '{"type":"object","properties":{"workspace":{"type":"string"}},"additionalProperties":false}',
        (PortableToolDescription(operation_name="probe", description="Test", input_schema={}),), "Test", targets,
    )
    receipt = await DatabaseManagedConnectorStore(catalog_database).submit(PortableConnectorSubmission(draft, "profile", snapshot, author))
    assert isinstance(receipt, ManagedConnectorReceipt)
    connector = receipt.connector_id
    await store.put(PortableHttpAuthenticationKey(connector, draft.revision_id, "old"), _BEARER)
    version = (await store.read(connector)).configured["old"].version
    current = await DatabaseManagedConnectorCatalogStore(catalog_database).read_configuration(connector)
    return BindingBatch(
        connector, draft.revision_id, current.revision, {"workspace": "private-setting"},
        {"old": RemoveBinding.REMOVE, "bearer": _BEARER, "header": _HEADER, "oauth": _OAUTH}, {"old": version},
        frozenset({"expected_active_revision_id", "expected_revision", "configuration", "http_targets", "expected_http_versions"}),
    )


@pytest_asyncio.fixture
async def target(catalog_database: Database, store: DatabasePortableHttpAuthenticationStore, command: BindingBatch) -> PreparedBindingBatch:
    async with catalog_database.read_session() as session:
        return await BindingBatchService(store, _KEY).prepare_in_session(
            session, command, interaction_id=_INTERACTION, issuer="issuer", subject="subject",
        )


async def test_other_worker_matches_reordered_command_without_persisting_inputs(
    store: DatabasePortableHttpAuthenticationStore, command: BindingBatch, target: PreparedBindingBatch,
) -> None:
    worker = BindingBatchService(store, _KEY)
    encoded = target.model_dump_json()
    assert "private" not in encoded + repr(worker) + repr(command)
    assert command.expected_revision not in encoded
    restored = PreparedBindingBatch.model_validate_json(encoded)
    reordered = replace(command, http_targets=dict(reversed(command.http_targets.items())))
    worker.require_match(restored, reordered, interaction_id=_INTERACTION, issuer="issuer", subject="subject")
    with pytest.raises(ValidationError):
        PreparedBindingBatch.model_validate({**target.model_dump(), "updated": ("bearer",)})


@pytest.mark.parametrize(("name", "replacement"), [
    ("bearer", _BEARER.model_copy(update={"bearer_token": SecretStr("changed")})),
    ("header", _HEADER.model_copy(update={"header_tokens": {**_HEADER.header_tokens, "last": SecretStr("changed")}})),
    ("oauth", _OAUTH.model_copy(update={"client_secret": SecretStr("changed")})),
    ("oauth", _OAUTH.model_copy(update={"client_id": "changed"})),
    ("oauth", _OAUTH.model_copy(update={"scopes": ["write", "read"]})),
])
async def test_one_changed_credential_field_invalidates_review(
    store: DatabasePortableHttpAuthenticationStore, command: BindingBatch, target: PreparedBindingBatch,
    name: str, replacement: PortableHttpAuthentication,
) -> None:
    changed = replace(command, http_targets={**command.http_targets, name: replacement})
    with pytest.raises(BindingBatchMismatch):
        BindingBatchService(store, _KEY).require_match(target, changed, interaction_id=_INTERACTION, issuer="issuer", subject="subject")


async def test_review_binds_actor_interaction_and_shared_key(
    store: DatabasePortableHttpAuthenticationStore, command: BindingBatch, target: PreparedBindingBatch,
) -> None:
    for key, interaction, issuer, subject in (
        ("rotated", _INTERACTION, "issuer", "subject"), (_KEY, uuid4(), "issuer", "subject"),
        (_KEY, _INTERACTION, "other", "subject"), (_KEY, _INTERACTION, "issuer", "other"),
    ):
        with pytest.raises(BindingBatchMismatch):
            BindingBatchService(store, key).require_match(target, command, interaction_id=interaction, issuer=issuer, subject=subject)
    with pytest.raises(BindingBatchUnavailable):
        BindingBatchService(store, " ").require_match(target, command, interaction_id=_INTERACTION, issuer="issuer", subject="subject")


async def test_absent_sibling_created_then_removed_invalidates_original_review(
    catalog_database: Database, store: DatabasePortableHttpAuthenticationStore, command: BindingBatch, target: PreparedBindingBatch,
) -> None:
    connector, revision = command.connector_id, command.expected_active_revision_id
    await store.put(PortableHttpAuthenticationKey(connector, revision, "bearer"), _BEARER)
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await remove_http_in_session(session, ManagedTargetKey.for_revision(connector, revision, "bearer"))
    async with catalog_database.read_session() as session:
        with pytest.raises(StaleConfiguration):
            await BindingBatchService(store, _KEY).stage_in_session(session, target, command)


async def test_only_explicit_settings_replacement_runs_normal_validation(
    catalog_database: Database, store: DatabasePortableHttpAuthenticationStore, command: BindingBatch,
) -> None:
    service = BindingBatchService(store, _KEY)
    omitted = replace(command, configuration=KeepSettings.UNCHANGED, supplied=command.supplied - {"configuration"})
    empty = replace(command, configuration={})
    calls: list[SavedConfiguration] = []

    async def reject(connector: UUID, revision: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        assert (connector, revision) == (command.connector_id, command.expected_active_revision_id)
        calls.append(settings)
        return ConnectorConfigurationCheckResult(valid=False)

    async with catalog_database.read_session() as session:
        async def prepare(batch: BindingBatch) -> PreparedBindingBatch:
            return await service.prepare_in_session(session, batch, interaction_id=_INTERACTION, issuer="issuer", subject="subject")

        with pytest.raises(RejectedSettings):
            await prepare(replace(command, configuration={"unknown": "invalid"}))
        unchanged, replacement = await prepare(omitted), await prepare(empty)
        with pytest.raises(BindingBatchMismatch):
            service.require_match(unchanged, empty, interaction_id=_INTERACTION, issuer="issuer", subject="subject")
        retained = await service.stage_in_session(session, unchanged, omitted)
        cleared = await service.stage_in_session(session, replacement, empty)
    assert await service.validate(retained, reject) is KeepSettings.UNCHANGED
    with pytest.raises(ConfigurationInvalid):
        await service.validate(cleared, reject)
    assert calls == [SavedConfiguration({})]
