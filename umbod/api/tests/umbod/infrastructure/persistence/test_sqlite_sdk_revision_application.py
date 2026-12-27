from asyncio import wait_for
from pathlib import Path
from uuid import UUID

import pytest
from messaging.models import MessagingEvent, StreamEvent

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.sdk_revision_application import (
    CANDIDATE_SOURCE, EDITOR, RevisionApplyScenario, RevisionTestRuntime, mixed_revision, prepare_apply_scenario,
)
from umbod.core.connectors.sdk.drafts import DraftReceipt
from umbod.core.connectors.sdk.drafts.queries import DraftReadFailure
from umbod.core.connectors.sdk.drafts.schema import DraftRow
from umbod.core.connectors.sdk.managed import http_binding_store, revision_application_store
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk.managed.factory import create_target_readiness
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.core.connectors.sdk.managed.readiness import prepare_sdk_bundle
from umbod.core.connectors.sdk.managed.revision_application import RevisionApplyError, RevisionApplyErrorCode
from umbod.core.connectors.sdk.managed.http_revision_store import HttpRevisionStrategy
from umbod.core.connectors.sdk.managed.revision_application_store import DatabaseRevisionReviewStore
from umbod.core.connectors.sdk.managed.revision_review import SdkRevisionStatus
from umbod.core.connectors.sdk.managed.runtime_projection import DatabaseSdkProjection, SdkAdmission, read_sdk_admission
from umbod.core.messaging import DatabaseEventStream
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import DatabaseSession, PersistenceOperationError, ReadSession


async def _unconfirmed_event(session: DatabaseSession, event: MessagingEvent) -> StreamEvent:
    await append_event_in_session(session, event)
    raise PersistenceOperationError("Event append acknowledgement failed")


@pytest.mark.asyncio
async def test_mixed_revision_reopens_with_only_retained_activation(tmp_path: Path) -> None:
    path = tmp_path / "sdk.sqlite"
    persistence = await prepared_sqlite_runtime(path)
    try:
        scenario = RevisionApplyScenario(persistence.database, RevisionTestRuntime())
        candidate = mixed_revision(scenario.runtime.manifests[CANDIDATE_SOURCE])
        scenario.runtime.manifests[CANDIDATE_SOURCE] = candidate
        _, _, command = await prepare_apply_scenario(scenario)
        await scenario.application.apply(EDITOR, command)
    finally:
        await persistence.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        reader = DatabasePinnedSdkSourceReader(reopened.database)
        bundle = await reader.read_pinned_bundle(command.connector_id)
        assert bundle.pin.revision.revision_id == command.candidate_revision_id
        assert bundle.inventory.capabilities.tools == candidate.tools
        assert bundle.inventory.capabilities.prompts == candidate.prompts
        assert bundle.inventory.capabilities.resources == candidate.resources
        http = DatabaseSdkHttpAuthenticationStore(reopened.database, AuthenticatedTextCipher(""), bearer_encryption_available=False)
        projection = DatabaseSdkProjection(reopened.database, create_target_readiness(reopened.database, http))
        retained, = await projection.read_capabilities()
        assert (retained.capability.kind, retained.capability.key, retained.direct_only) == ("tool", "greet", True)
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_failed_discovery_append_rolls_back_the_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    persistence = await prepared_sqlite_runtime(tmp_path / "sdk.sqlite")
    try:
        scenario = RevisionApplyScenario(persistence.database, RevisionTestRuntime())
        _, _, command = await prepare_apply_scenario(scenario)
        connector_id = command.connector_id
        reader = DatabasePinnedSdkSourceReader(scenario.database)
        http = DatabaseSdkHttpAuthenticationStore(scenario.database, AuthenticatedTextCipher(""), bearer_encryption_available=False)
        projection = DatabaseSdkProjection(scenario.database, create_target_readiness(scenario.database, http))
        old_bundle = await reader.read_pinned_bundle(connector_id)
        old_catalog = await projection.read_capabilities()
        old_configuration = await scenario.catalog.read_configuration(connector_id)
        old_readiness = (await scenario.store.read_snapshot(connector_id)).configuration
        async with scenario.database.read_session() as session:
            old_admission = await read_sdk_admission(session, connector_id, "tool", "greet")
        assert isinstance(old_admission, SdkAdmission)
        stream = DatabaseEventStream(scenario.database)
        checkpoint = (await stream.list_after(0, 20))[-1].sequence
        monkeypatch.setattr(http_binding_store, "append_event_in_session", _unconfirmed_event)

        with pytest.raises(RevisionApplyError) as failure:
            await scenario.application.apply(EDITOR, command)

        assert failure.value.code == RevisionApplyErrorCode.WRITE_UNCONFIRMED
        assert not await stream.list_after(checkpoint, 20)
        bundle = await reader.read_pinned_bundle(connector_id)
        assert bundle == old_bundle
        assert (await prepare_sdk_bundle(scenario.runtime, bundle)).source == old_bundle.source.source
        assert await projection.read_capabilities() == old_catalog
        assert await scenario.catalog.read_configuration(connector_id) == old_configuration
        assert (await scenario.store.read_snapshot(connector_id)).configuration == old_readiness
        async with scenario.database.read_session() as session:
            assert await read_sdk_admission(session, connector_id, "tool", "greet") == old_admission
    finally:
        await persistence.shutdown()


@pytest.mark.asyncio
async def test_status_uses_same_sqlite_snapshot_for_active_pin_and_shared_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    persistence = await prepared_sqlite_runtime(tmp_path / "sdk.sqlite")
    try:
        scenario = RevisionApplyScenario(persistence.database, RevisionTestRuntime())
        _, original, command = await prepare_apply_scenario(scenario)
        store = DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http))
        find_shared_draft = revision_application_store.find_shared_draft

        async def advance_before_head_read(session: ReadSession, draft_id: UUID) -> DraftRow | DraftReadFailure:
            monkeypatch.setattr(revision_application_store, "find_shared_draft", find_shared_draft)
            await scenario.application.apply(EDITOR, command)
            revised = await scenario.drafts.save_revision(EDITOR, draft_id, command.candidate_revision_id, "later head")
            assert isinstance(revised, DraftReceipt)
            return await find_shared_draft(session, draft_id)

        monkeypatch.setattr(revision_application_store, "find_shared_draft", advance_before_head_read)

        status = await wait_for(store.read_status(command.connector_id, authoring_enabled=True), timeout=5)

        assert status == SdkRevisionStatus(original.revision_id, command.candidate_revision_id, True, True)
        current = await store.read_status(command.connector_id, authoring_enabled=True)
        assert current.active_revision_id == command.candidate_revision_id
        assert current.candidate == (await scenario.drafts.read_draft(EDITOR, original.draft_id)).metadata.head_revision_id
    finally:
        await persistence.shutdown()
