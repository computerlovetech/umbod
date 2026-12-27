from base64 import b64encode
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import JsonValue
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.sdk_configuration import save_settings
from tests.support.sdk_revision_application import (
    AUTHOR, BASELINE_SOURCE, EDITOR, SAVED_VALUES, RevisionApplyScenario, RevisionTestRuntime, mark_configuration_ready,
)
from umbod.core.connectors.sdk.contracts import PreparedSdkConnector
from umbod.core.connectors.sdk.draft_validation import ValidationOutcome
from umbod.core.connectors.sdk.drafts import DraftReceipt
from umbod.core.connectors.sdk.installed.models import InstalledOrigin, InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision
from umbod.core.connectors.sdk.managed.icons import read_managed_icons
from umbod.core.connectors.sdk.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.sdk.managed.revision_application import SdkRevisionApplication
from umbod.core.connectors.sdk.managed.revision_inspection import managed_revision_inspection
from umbod.core.connectors.sdk.source import ConnectorSource, as_bundle, make_source, source_digest
from umbod.core.connectors.sdk.validation import json_snapshot
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store

_FIRST = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><circle r="4" fill="red"/></svg>'
_NEXT = _FIRST.replace("red", "blue")


def _url(icon: str) -> str:
    return "data:image/svg+xml;base64," + b64encode(icon.encode()).decode()


@dataclass(frozen=True)
class _PackageReader:
    source: ConnectorSource

    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {"greeter": self.source}


class _Runtime(RevisionTestRuntime):
    async def validate(self, source: ConnectorSource) -> ValidationOutcome:
        return await super().validate(as_bundle(source).entry)

    async def prepare(self, source: ConnectorSource) -> PreparedSdkConnector:
        prepared = await super().prepare(as_bundle(source).entry)
        return PreparedSdkConnector(source, source_digest(source), json_snapshot(prepared.manifest))

    async def check_configuration(
        self, connector: PreparedSdkConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        assert configuration == SAVED_VALUES
        return self.check_result


async def _stage_changes(database: Database) -> tuple[ApplySdkRevision, ApplySdkRevision]:
    runtime = _Runtime()
    scenario = RevisionApplyScenario(database, runtime)
    baseline = make_source(BASELINE_SOURCE, {"icon.svg": _FIRST})
    candidate = make_source(BASELINE_SOURCE, {"icon.svg": _NEXT})
    package = InstalledPackage("example-tools", "/data/example_tools-1.dist-info", ("greeter",))
    for generation, source in enumerate((baseline, candidate), 1):
        result = await reconcile_installed(database, InstalledSelection(generation, (package,)), runtime, _PackageReader(source))
        assert result is ReconcileResult.APPLIED
    installed, = await scenario.catalog.list_connectors()
    assert isinstance(installed.origin, InstalledOrigin)
    pending = installed.origin.candidate
    assert isinstance(pending, DraftReceipt)
    active = await scenario.catalog.read_active_revision_id(installed.connector_id)
    draft = await scenario.drafts.create(AUTHOR, baseline)
    shared = await scenario.submission.submit(AUTHOR, draft.draft_id, draft.revision_id)
    assert isinstance(shared, ManagedConnectorReceipt)
    saved = await scenario.drafts.save_revision(EDITOR, draft.draft_id, draft.revision_id, candidate)
    assert isinstance(saved, DraftReceipt)
    assert draft.source_sha256 != saved.source_sha256 == pending.source_sha256
    publishing = await create_connector_publishing_store(database)
    for connector_id in (installed.connector_id, shared.connector_id):
        await save_settings(database, connector_id, SAVED_VALUES)
        await mark_configuration_ready(database, connector_id)
        await publishing.publish_connector(sdk_permission_id(connector_id))
    return (
        ApplySdkRevision(installed.connector_id, pending.revision_id, active),
        ApplySdkRevision(shared.connector_id, saved.revision_id, draft.revision_id),
    )


async def _icons(database: Database, ids: tuple[UUID, ...]) -> dict[UUID, str]:
    async with database.read_session() as session:
        return await read_managed_icons(session, ids)


@pytest.mark.asyncio
async def test_icon_only_changes_survive_restart_and_switch_independently_on_approval(tmp_path: Path) -> None:
    path = tmp_path / "icons.sqlite"
    first = await prepared_sqlite_runtime(path)
    try:
        installed, shared = await _stage_changes(first.database)
        ids = (installed.connector_id, shared.connector_id)
        original = dict.fromkeys(ids, _url(_FIRST))
        assert await _icons(first.database, ids) == original
    finally:
        await first.shutdown()

    restarted = await prepared_sqlite_runtime(path)
    try:
        assert await _icons(restarted.database, ids) == original
        runtime = _Runtime()
        scenario = RevisionApplyScenario(restarted.database, runtime)
        inspection = managed_revision_inspection(restarted.database, scenario.validation)
        await SdkRevisionApplication(scenario.store, inspection, runtime).apply(EDITOR, installed)
        assert await _icons(restarted.database, ids) == {ids[0]: _url(_NEXT), ids[1]: _url(_FIRST)}
        await scenario.application.apply(EDITOR, shared)
        assert await _icons(restarted.database, ids) == dict.fromkeys(ids, _url(_NEXT))
    finally:
        await restarted.shutdown()
