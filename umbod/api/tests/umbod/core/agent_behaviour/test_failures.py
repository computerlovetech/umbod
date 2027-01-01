from asyncio import CancelledError
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from enum import Enum, auto
from unittest.mock import create_autospec
from uuid import uuid4

import pytest
from pydantic import BaseModel

from umbod.core.agent_behaviour import AgentBehaviourService, PublishConfiguration, ReportNotFound, ReportQuery, StorageUnavailable, SubmitDiagnosticReport
from umbod.core.agent_behaviour.defaults import get_default_configuration
from umbod.core.agent_behaviour.store import DatabaseAgentBehaviourStore
from umbod.core.callers import CallerContext
from umbod.core.persistence import Database, DatabaseSession, ReadSession, Table, TransactionMode
from .conftest import Clock


class LostAcknowledgementDatabase:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def ensure_schema(self, tables: Sequence[Table[BaseModel, BaseModel]]) -> None:
        await self._database.ensure_schema(tables)

    def read_session(self) -> AbstractAsyncContextManager[ReadSession]:
        return self._database.read_session()

    @asynccontextmanager
    async def session(self, *, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with self._database.session(mode=mode) as session:
            yield session
        raise RuntimeError("private persistence details")


class ReadPhase(Enum):
    ENTER = auto()
    QUERY = auto()
    EXIT = auto()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", list(ReadPhase))
@pytest.mark.parametrize("failure", [RuntimeError("private persistence details"), CancelledError()])
async def test_failed_configuration_read_never_seeds_defaults(phase: ReadPhase, failure: BaseException) -> None:
    database = create_autospec(Database, instance=True)
    read_session = create_autospec(ReadSession, instance=True)
    if phase is ReadPhase.QUERY:
        read_session.find_one.side_effect = failure
    else:
        read_session.find_one.return_value = None

    @asynccontextmanager
    async def open_read_session() -> AsyncIterator[ReadSession]:
        if phase is ReadPhase.ENTER:
            raise failure
        yield read_session
        if phase is ReadPhase.EXIT:
            raise failure

    database.read_session.side_effect = open_read_session
    store = DatabaseAgentBehaviourStore(database, get_default_configuration())

    if isinstance(failure, CancelledError):
        with pytest.raises(CancelledError) as captured:
            await store.get_configuration()
        assert captured.value is failure
    else:
        with pytest.raises(StorageUnavailable, match=r"^storage_unavailable$"):
            await store.get_configuration()
    database.session.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("query_fails", "expected"), [(True, StorageUnavailable), (False, ReportNotFound)])
async def test_only_a_successful_empty_report_read_means_not_found(
    clock: Clock, query_fails: bool, expected: type[Exception],
) -> None:
    database = create_autospec(Database, instance=True)
    read_session = create_autospec(ReadSession, instance=True)
    read_session.find_one.return_value = None
    if query_fails:
        read_session.find_one.side_effect = ReportNotFound()
    database.read_session.return_value.__aenter__.return_value = read_session
    store = DatabaseAgentBehaviourStore(database, get_default_configuration())

    with pytest.raises(expected):
        await store.get_report(uuid4(), clock())


@pytest.mark.asyncio
async def test_lost_commit_acknowledgement_is_safely_deduplicated_on_retry(database: Database, service: AgentBehaviourService, clock: Clock, publication: PublishConfiguration, caller: CallerContext, submission: SubmitDiagnosticReport) -> None:
    await service.publish_configuration(publication)
    lossy = AgentBehaviourService(DatabaseAgentBehaviourStore(LostAcknowledgementDatabase(database), get_default_configuration()), clock, uuid4)
    with pytest.raises(StorageUnavailable) as captured:
        await lossy.submit_report(caller, submission)
    assert captured.value.code == "storage_unavailable"
    assert str(captured.value) == captured.value.code
    receipt = await service.submit_report(caller, submission)
    assert receipt.duplicate is True
    assert (await service.list_reports(ReportQuery())).total == 1
