from contextlib import AsyncExitStack
from enum import StrEnum
from typing import Never, override

from umbod.core.connectors.sdk.draft_validation.ports import DraftSourceValidator, DraftValidatorStartupUnavailable
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.connectors.sdk.installed.models import ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.diagnostics import PublishingSignalFailureHandler
from umbod.core.persistence import Database
from umbod.core.signals import Signal
from umbod.infrastructure import create_installed_connector_input, open_sdk_draft_validator
from umbod.logging import LogSeverity, StructuredLogRecord, create_application_failure_signal, emit_structured_record


class _UnavailableValidator(DraftSourceValidator):
    @property
    @override
    def profile_id(self) -> Never:
        raise DraftValidatorStartupUnavailable

    @override
    async def validate(self, source: ConnectorSource) -> Never:
        raise DraftValidatorStartupUnavailable


class _SelectionError(StrEnum):
    INVALID = "invalid_selection"


type _StartupOutcome = ReconcileResult | _SelectionError


def _log_reconciliation(outcome: _StartupOutcome) -> None:
    successful = outcome in (ReconcileResult.APPLIED, ReconcileResult.UNCHANGED)
    emit_structured_record(StructuredLogRecord(
        body=f"Installed connector reconciliation: {outcome.value}",
        severity=LogSeverity.INFO if successful else LogSeverity.WARNING,
        event_name="connector.installed.reconciliation",
        attributes={"outcome": outcome.value},
    ))


async def _reconcile(database: Database, document: str) -> _StartupOutcome:
    delivery = create_installed_connector_input(document)
    if delivery is None:
        return _SelectionError.INVALID
    selection, reader = delivery
    async with AsyncExitStack() as resources:
        validator: DraftSourceValidator
        try:
            validator = await resources.enter_async_context(
                open_sdk_draft_validator(max_processes=1, deadline_seconds=8.0),
            )
        except DraftValidatorStartupUnavailable:
            validator = _UnavailableValidator()
        return await reconcile_installed(database, selection, validator, reader)


async def start_installed_connectors(database: Database, document: str) -> None:
    outcomes = Signal[_StartupOutcome](PublishingSignalFailureHandler(create_application_failure_signal()))
    outcomes.connect("installed.reconciliation.logging", _log_reconciliation)
    outcomes.send(await _reconcile(database, document))
