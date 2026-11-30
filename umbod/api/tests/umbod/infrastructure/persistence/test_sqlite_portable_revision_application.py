from pathlib import Path

import pytest
from messaging.models import MessagingEvent, StreamEvent

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.portable_revision_application import EDITOR, RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from umbod.core.connectors.portable.managed import readiness_store
from umbod.core.connectors.portable.managed.pinned_source import DatabasePinnedPortableSourceReader
from umbod.core.connectors.portable.managed.readiness import prepare_portable_bundle
from umbod.core.connectors.portable.managed.revision_application import RevisionApplyError, RevisionApplyErrorCode
from umbod.core.connectors.portable.managed.runtime_projection import DatabasePortableToolProjection, PortableToolAdmission, read_portable_admission
from umbod.core.messaging import DatabaseEventStream
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import DatabaseSession


async def _unconfirmed_event(session: DatabaseSession, event: MessagingEvent) -> StreamEvent:
    await append_event_in_session(session, event)
    raise RuntimeError("Event append acknowledgement failed")


@pytest.mark.asyncio
async def test_failed_discovery_append_rolls_back_the_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    persistence = await prepared_sqlite_runtime(tmp_path / "portable.sqlite")
    try:
        scenario = RevisionApplyScenario(persistence.database, RevisionTestRuntime())
        _, _, command = await prepare_apply_scenario(scenario)
        connector_id = command.connector_id
        reader = DatabasePinnedPortableSourceReader(scenario.database)
        projection = DatabasePortableToolProjection(scenario.database)
        old_bundle = await reader.read_pinned_bundle(connector_id)
        old_catalog = await projection.read_tools()
        old_configuration = await scenario.catalog.read_configuration(connector_id)
        old_readiness = await scenario.readiness.read_ready_configuration(connector_id)
        async with scenario.database.read_session() as session:
            old_admission = await read_portable_admission(session, connector_id, "greet")
        assert isinstance(old_admission, PortableToolAdmission)
        stream = DatabaseEventStream(scenario.database)
        checkpoint = (await stream.list_after(0, 20))[-1].sequence
        monkeypatch.setattr(readiness_store, "append_event_in_session", _unconfirmed_event)

        with pytest.raises(RevisionApplyError) as failure:
            await scenario.application.apply(EDITOR, command)

        assert failure.value.code == RevisionApplyErrorCode.WRITE_UNCONFIRMED
        assert not await stream.list_after(checkpoint, 20)
        bundle = await reader.read_pinned_bundle(connector_id)
        assert bundle == old_bundle
        assert (await prepare_portable_bundle(scenario.runtime, bundle)).source == old_bundle.source.source
        assert await projection.read_tools() == old_catalog
        assert await scenario.catalog.read_configuration(connector_id) == old_configuration
        assert await scenario.readiness.read_ready_configuration(connector_id) == old_readiness
        async with scenario.database.read_session() as session:
            assert await read_portable_admission(session, connector_id, "greet") == old_admission
    finally:
        await persistence.shutdown()
