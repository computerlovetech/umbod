from asyncio import CancelledError, Event, TaskGroup, wait, wait_for
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Never
from uuid import UUID

import pytest

from tests.support.application_failures import CapturingApplicationFailures
from umbod.core.connectors.portable.draft_validation import DraftValidationUnavailable, PortableDraftValidation
from umbod.core.connectors.portable.draft_validation.ports import DraftSourceValidator
from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor, DraftRevision
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind
from umbod.mcp.portable_drafts import PortableDraftValidationRuntime


class _UnusedValidator:
    profile_id: str = "test-profile"

    async def validate(self, source: str) -> Never:
        raise AssertionError("Validation should not run during a lifespan test")


class _AssemblyOnlyValidation(PortableDraftValidation):
    def __init__(self, validator: DraftSourceValidator) -> None:
        self._profile_id = validator.profile_id

    @property
    def profile_id(self) -> str:
        return self._profile_id

    async def validate_revision(self, caller: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID) -> Never:
        raise AssertionError("Validation should not run during a lifespan test")

    async def validate_saved_revision(self, revision: DraftRevision) -> Never:
        raise AssertionError("Validation should not run during a lifespan test")


class _FailingApplicationFailures(CapturingApplicationFailures):
    def send(self, event: ApplicationFailure) -> None:
        super().send(event)
        raise RuntimeError("private publisher details")


@pytest.mark.asyncio
@pytest.mark.parametrize("publisher_fails", [False, True])
async def test_validation_assembly_failure_closes_open_validator_before_serving(
    publisher_fails: bool,
) -> None:
    failures = _FailingApplicationFailures() if publisher_fails else CapturingApplicationFailures()
    closes = 0

    @asynccontextmanager
    async def open_validator() -> AsyncIterator[DraftSourceValidator]:
        nonlocal closes
        try:
            yield _UnusedValidator()
        finally:
            closes += 1

    def fail_assembly(validator: DraftSourceValidator) -> Never:
        raise LookupError("private startup details")

    runtime = PortableDraftValidationRuntime(
        open_validator=open_validator, build_validation=fail_assembly, application_failures=failures,
    )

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
) -> None:
    failures = CapturingApplicationFailures()
    ready = Event()
    release = Event()
    closed = Event()

    @asynccontextmanager
    async def open_validator() -> AsyncIterator[DraftSourceValidator]:
        try:
            if during_setup:
                ready.set()
                await release.wait()
            yield _UnusedValidator()
        finally:
            closed.set()

    runtime = PortableDraftValidationRuntime(
        open_validator=open_validator, build_validation=_AssemblyOnlyValidation, application_failures=failures,
    )

    async def serve() -> None:
        async with runtime.lifespan(authenticated_transport=True):
            assert not during_setup
            assert runtime.current().profile_id == _UnusedValidator.profile_id
            ready.set()
            await release.wait()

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
