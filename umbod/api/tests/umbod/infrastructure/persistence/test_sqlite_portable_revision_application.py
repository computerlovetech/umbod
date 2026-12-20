from asyncio import wait_for
from pathlib import Path
from uuid import UUID

import pytest
from messaging.models import MessagingEvent, StreamEvent

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.portable_revision_application import EDITOR, RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from umbod.core.connectors.portable.drafts import DraftReceipt
from umbod.core.connectors.portable.drafts.queries import DraftReadFailure
from umbod.core.connectors.portable.drafts.schema import DraftRow
from umbod.core.connectors.portable.managed import http_binding_store, revision_application_store
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.portable.managed.factory import create_target_readiness
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.pinned_source import DatabasePinnedPortableSourceReader
from umbod.core.connectors.portable.managed.readiness import prepare_portable_bundle
from umbod.core.connectors.portable.managed.revision_application import RevisionApplyError, RevisionApplyErrorCode
from umbod.core.connectors.portable.managed.http_revision_store import HttpRevisionStrategy
from umbod.core.connectors.portable.managed.revision_application_store import DatabaseRevisionReviewStore
from umbod.core.connectors.portable.managed.revision_review import PortableRevisionStatus
from umbod.core.connectors.portable.managed.runtime_projection import DatabasePortableToolProjection, PortableToolAdmission, read_portable_admission
from umbod.core.messaging import DatabaseEventStream
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import DatabaseSession, PersistenceOperationError, ReadSession


async def _unconfirmed_event(session: DatabaseSession, event: MessagingEvent) -> StreamEvent:
    await append_event_in_session(session, event)
    raise PersistenceOperationError("Event append acknowledgement failed")


@pytest.mark.asyncio
async def test_failed_discovery_append_rolls_back_the_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    persistence = await prepared_sqlite_runtime(tmp_path / "portable.sqlite")
    try:
        scenario = RevisionApplyScenario(persistence.database, RevisionTestRuntime())
        _, _, command = await prepare_apply_scenario(scenario)
        connector_id = command.connector_id
        reader = DatabasePinnedPortableSourceReader(scenario.database)
        http = DatabasePortableHttpAuthenticationStore(scenario.database, AuthenticatedTextCipher(""), bearer_encryption_available=False)
        projection = DatabasePortableToolProjection(scenario.database, create_target_readiness(scenario.database, http))
        old_bundle = await reader.read_pinned_bundle(connector_id)
        old_catalog = await projection.read_tools()
        old_configuration = await scenario.catalog.read_configuration(connector_id)
        old_readiness = (await scenario.store.read_snapshot(connector_id)).configuration
        async with scenario.database.read_session() as session:
            old_admission = await read_portable_admission(session, connector_id, "greet")
        assert isinstance(old_admission, PortableToolAdmission)
        stream = DatabaseEventStream(scenario.database)
        checkpoint = (await stream.list_after(0, 20))[-1].sequence
        monkeypatch.setattr(http_binding_store, "append_event_in_session", _unconfirmed_event)

        with pytest.raises(RevisionApplyError) as failure:
            await scenario.application.apply(EDITOR, command)

        assert failure.value.code == RevisionApplyErrorCode.WRITE_UNCONFIRMED
        assert not await stream.list_after(checkpoint, 20)
        bundle = await reader.read_pinned_bundle(connector_id)
        assert bundle == old_bundle
        assert (await prepare_portable_bundle(scenario.runtime, bundle)).source == old_bundle.source.source
        assert await projection.read_tools() == old_catalog
        assert await scenario.catalog.read_configuration(connector_id) == old_configuration
        assert (await scenario.store.read_snapshot(connector_id)).configuration == old_readiness
        async with scenario.database.read_session() as session:
            assert await read_portable_admission(session, connector_id, "greet") == old_admission
    finally:
        await persistence.shutdown()


@pytest.mark.asyncio
async def test_status_uses_same_sqlite_snapshot_for_active_pin_and_shared_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    persistence = await prepared_sqlite_runtime(tmp_path / "portable.sqlite")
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

        assert status == PortableRevisionStatus(original.revision_id, command.candidate_revision_id, True, True)
        current = await store.read_status(command.connector_id, authoring_enabled=True)
        assert current.active_revision_id == command.candidate_revision_id
        assert current.candidate == (await scenario.drafts.read_draft(EDITOR, original.draft_id)).metadata.head_revision_id
    finally:
        await persistence.shutdown()
