from asyncio import CancelledError, Event, TaskGroup, wait, wait_for
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Never

import pytest
import pytest_asyncio

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.application_failures import CapturingApplicationFailures
from umbod.core.connectors.portable.draft_validation import DraftValidationUnavailable
from umbod.core.connectors.portable.draft_validation.ports import DraftSourceValidator
from umbod.core.connectors.portable.drafts import PortableConnectorDrafts
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind
from umbod.mcp import portable_drafts


class _UnusedValidator:
    profile_id: str = "test-profile"

    async def validate(self, source: str) -> Never:
        raise AssertionError("Validation should not run during a lifespan test")


@pytest_asyncio.fixture
async def validation_runtime() -> AsyncIterator[tuple[portable_drafts.PortableDraftValidationRuntime, CapturingApplicationFailures]]:
    persistence = create_inmemory_runtime()
    failures = CapturingApplicationFailures()
    try:
        yield portable_drafts.PortableDraftValidationRuntime(persistence.database, failures), failures
    finally:
        await persistence.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("publisher_fails", [False, True])
async def test_validation_assembly_failure_closes_open_validator_before_serving(
    publisher_fails: bool,
    validation_runtime: tuple[portable_drafts.PortableDraftValidationRuntime, CapturingApplicationFailures],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, failures = validation_runtime
    closes = 0

    @asynccontextmanager
    async def open_validator(*, max_processes: int, deadline_seconds: float) -> AsyncIterator[DraftSourceValidator]:
        nonlocal closes
        try:
            yield _UnusedValidator()
        finally:
            closes += 1

    def fail_assembly(
        drafts: PortableConnectorDrafts, validator: DraftSourceValidator, max_concurrent_validations: int,
    ) -> Never:
        raise LookupError("private startup details")

    monkeypatch.setattr(portable_drafts, "open_portable_draft_validator", open_validator)
    monkeypatch.setattr(portable_drafts, "PortableDraftValidation", fail_assembly)
    if publisher_fails:
        record = failures.send

        def fail_publication(event: ApplicationFailure) -> None:
            record(event)
            raise RuntimeError("private publisher details")

        monkeypatch.setattr(failures, "send", fail_publication)

    async with runtime.lifespan(authenticated_transport=True):
        assert closes == 1
        with pytest.raises(DraftValidationUnavailable, match="Could not start draft validation"):
            runtime.current()

    assert closes == 1
    assert [event.kind for event in failures.events] == [ApplicationFailureKind.PORTABLE_DRAFT_VALIDATION_STARTUP]


@pytest.mark.asyncio
@pytest.mark.parametrize("during_setup", [True, False], ids=["during_startup", "while_serving"])
async def test_validation_lifespan_cancellation_releases_resources_without_startup_failure(
    during_setup: bool,
    validation_runtime: tuple[portable_drafts.PortableDraftValidationRuntime, CapturingApplicationFailures],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, failures = validation_runtime
    ready = Event()
    release = Event()
    closed = Event()

    @asynccontextmanager
    async def open_validator(*, max_processes: int, deadline_seconds: float) -> AsyncIterator[DraftSourceValidator]:
        try:
            if during_setup:
                ready.set()
                await release.wait()
            yield _UnusedValidator()
        finally:
            closed.set()

    async def serve() -> None:
        async with runtime.lifespan(authenticated_transport=True):
            assert not during_setup
            assert runtime.current().profile_id == _UnusedValidator.profile_id
            ready.set()
            await release.wait()

    monkeypatch.setattr(portable_drafts, "open_portable_draft_validator", open_validator)

    async with TaskGroup() as tasks:
        task = tasks.create_task(serve())
        await wait_for(ready.wait(), timeout=2)
        task.cancel()
        done, _ = await wait((task,), timeout=2)
        assert task in done
        with pytest.raises(CancelledError):
            task.result()

    assert closed.is_set()
    assert failures.events == []
    with pytest.raises(DraftValidationUnavailable):
        runtime.current()
