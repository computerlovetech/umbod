from collections.abc import AsyncIterator
from copy import deepcopy
from dataclasses import dataclass
from uuid import UUID

import pytest
import pytest_asyncio
from pydantic_monty import AsyncMonty

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.sdk_configuration import allow_commit, configuration_targets
from tests.support.sdk_inputs import invalid_tasks, task_arguments, task_schema
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk import SdkConnectorRuntime, SdkExecutionError, SdkExecutionLimits
from umbod.core.connectors.sdk.draft_validation import SdkDraftValidation
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, SdkConnectorDrafts
from umbod.core.connectors.sdk.installed.models import InstalledOrigin, InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed.administration import ManagedSdkAdministration
from umbod.core.connectors.sdk.managed.catalog_models import ManagedInventoryAvailable
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.configuration import (
    apply_reviewed_configuration_in_session, prepare_configuration_in_session, validate_candidate,
)
from umbod.core.connectors.sdk.managed.configuration_schema import UnsupportedManagedManifest
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.core.connectors.sdk.managed.readiness import prepare_sdk_bundle
from umbod.core.connectors.sdk.managed.readiness_store import DatabaseManagedSdkReadinessStore
from umbod.core.connectors.sdk.managed.schema import MANAGED_INVENTORY_TABLE, ManagedInventoryKey
from umbod.core.connectors.sdk.managed.service import ManagedSubmissionInvalidRevision, ManagedSubmissionResult, SdkConnectorSubmit
from umbod.core.connectors.sdk.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.source import ConnectorSource, make_source
from umbod.core.connectors.sdk.targets import TargetRegistry, http_target
from umbod.core.persistence import AllFields, Database, NoFilter, Query, TransactionMode, Unordered, UpsertCommand
from umbod.infrastructure.sdk_connectors import MontyDraftSourceValidator, MontySdkSandbox, sdk_mount
from umbod.infrastructure.sdk_connectors.bindings import SDK_BINDINGS


pytestmark = pytest.mark.asyncio(loop_scope="module")
_AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://issuer.example", "author"))
_PACKAGE = InstalledPackage("library", "/library.dist-info", ("books",))
_HEADER = """
from umbod_sdk.connectors import ConfigurationCheckResult, Connector, UploadedFile
from umbod_sdk.connectors.http import HttpContext
from library_helper import title

empty = {"type": "object", "properties": {}, "additionalProperties": False}
connector = Connector(
    id="library", name=title, description="Library records.",
    capability_description="Read books.", configuration=empty,
)

@connector.configuration_check
async def check(*, configuration: dict[str, object], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()
"""
_PROMPT = """
@connector.prompt(name="view", description="Describe a book.", input_schema=empty)
async def describe(*, configuration: dict[str, object], context: HttpContext) -> str:
    return title
"""
_FIXED = """
@connector.resource("docs://library", name="overview", description="Overview.", input_schema=empty)
async def overview(*, configuration: dict[str, object], context: HttpContext) -> str:
    return title
"""
_TEMPLATE = """
@connector.resource(
    "docs://library/{book}", name="detail", description="Book details.",
    input_schema={"type": "object", "properties": {"book": {"type": "string"}}, "required": ["book"], "additionalProperties": False},
)
async def detail(*, configuration: dict[str, object], context: HttpContext, book: str) -> str:
    return book
"""
_UPLOAD = """
@connector.tool(name="view", description="Inspect a book.", upload="document")
async def inspect(*, configuration: dict[str, object], context: HttpContext, document: UploadedFile) -> int:
    return document.size
"""
_TOOL = """
@connector.tool(name="list_books", description="List books.", input_schema=empty, output_schema={"type": "string"})
async def list_books(*, configuration: dict[str, object], context: HttpContext) -> str:
    return title
"""


@dataclass(frozen=True)
class _PackageReader:
    source: ConnectorSource

    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {"books": self.source}


@pytest_asyncio.fixture(loop_scope="module")
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def sandbox() -> AsyncIterator[tuple[MontyDraftSourceValidator, SdkConnectorRuntime]]:
    with sdk_mount() as mount:
        async with AsyncMonty(max_processes=1) as pool:
            runtime = SdkConnectorRuntime(
                MontySdkSandbox(pool, mount, SDK_BINDINGS), SdkExecutionLimits(5), TargetRegistry(http_target(5)),
            )
            yield MontyDraftSourceValidator(pool, mount, 8), runtime


def _source(declarations: str) -> ConnectorSource:
    return make_source(_HEADER + declarations, {"library_helper.py": 'title = "Library"', "books.txt": "Atlas"})


async def _submit(
    database: Database, validator: MontyDraftSourceValidator, source: ConnectorSource,
) -> ManagedSubmissionResult:
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    saved = await drafts.create(_AUTHOR, source)
    validation = SdkDraftValidation(drafts, validator, 1)
    submit = SdkConnectorSubmit(drafts, lambda: validation, DatabaseManagedConnectorStore(database))
    return await submit.submit(_AUTHOR, saved.draft_id, saved.revision_id)


async def _deliver_both(database: Database, validator: MontyDraftSourceValidator, source: ConnectorSource) -> tuple[UUID, UUID]:
    result = await reconcile_installed(database, InstalledSelection(1, (_PACKAGE,)), validator, _PackageReader(source))
    assert result is ReconcileResult.APPLIED
    catalog = DatabaseManagedConnectorCatalogStore(database)
    installed, = await catalog.list_connectors()
    assert isinstance(installed.origin, InstalledOrigin)
    authored = await _submit(database, validator, source)
    assert isinstance(authored, ManagedConnectorReceipt)
    assert installed.connector_id != authored.connector_id
    return installed.connector_id, authored.connector_id


async def _configure(database: Database, admin: ManagedSdkAdministration, identifier: UUID) -> None:
    catalog = DatabaseManagedConnectorCatalogStore(database)
    current = await catalog.read_configuration(identifier)
    async with database.read_session() as session:
        proposal = await prepare_configuration_in_session(
            session, identifier, {}, expected_revision=current.revision, expected_active_revision_id=UUID(current.active_revision_id),
            changes=(), targets=configuration_targets(database),
        )
    checked = await validate_candidate(proposal, admin.check_settings)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await apply_reviewed_configuration_in_session(session, proposal, checked, guard=allow_commit)


async def _damage_inventory(database: Database) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        rows = await session.find_many(MANAGED_INVENTORY_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        for row in rows:
            assert isinstance(row.tool_keys, dict)
            damaged = deepcopy(row.tool_keys)
            damaged["capabilities"]["connection_test"] = "undeclared"
            key = ManagedInventoryKey(connector_id=row.connector_id)
            await session.upsert(MANAGED_INVENTORY_TABLE, UpsertCommand(key=key, row=row.model_copy(update={"tool_keys": damaged})))


@pytest.mark.parametrize(("declarations", "identities"), [
    (_PROMPT, {("prompt", "view")}),
    (_FIXED, {("resource", "docs://library")}),
    (_TEMPLATE, {("resource_template", "docs://library/{book}")}),
    (_TOOL, {("tool", "list_books")}),
    (_PROMPT + _FIXED + _TEMPLATE + _UPLOAD + _TOOL, {
        ("prompt", "view"), ("resource", "docs://library"), ("resource_template", "docs://library/{book}"),
        ("tool", "view"), ("tool", "list_books"),
    }),
], ids=["prompt", "fixed", "template", "ordinary", "mixed"])
async def test_both_origins_publish_complete_offline_inventory_before_any_activation(
    database: Database, sandbox: tuple[MontyDraftSourceValidator, SdkConnectorRuntime],
    declarations: str, identities: set[tuple[str, str]],
) -> None:
    validator, runtime = sandbox
    source = _source(declarations)
    identifiers = await _deliver_both(database, validator, source)
    expected = await DatabaseManagedConnectorCatalogStore(database).read_inventory(identifiers[0])
    assert isinstance(expected, ManagedInventoryAvailable)
    assert expected.capabilities.identities == identities
    assert expected.capabilities.direct_only == (_UPLOAD in declarations)
    http = DatabaseSdkHttpAuthenticationStore(database, AuthenticatedTextCipher("offline"), bearer_encryption_available=True)
    admin = await create_managed_sdk_administration(database, runtime, http, supported_deployment=True)
    for identifier in identifiers:
        bundle = await DatabasePinnedSdkSourceReader(database).read_pinned_bundle(identifier)
        assert bundle.source.source == source
        assert bundle.inventory == expected
        assert not (await admin.runtime_status(identifier)).published
        await _configure(database, admin, identifier)
        await admin.publish(identifier)
        status = await admin.runtime_state(identifier)
        assert status.ready and status.published and not any(tool.enabled for tool in status.tools)

    await _damage_inventory(database)
    for identifier in identifiers:
        assert not await DatabaseManagedSdkReadinessStore(database).is_ready(identifier)
        assert not (await admin.runtime_status(identifier)).supported


@pytest.mark.parametrize("reads", ["", _PROMPT], ids=["version-two", "version-three"])
async def test_recursive_inputs_are_checked_in_monty_for_both_delivery_origins(
    database: Database, sandbox: tuple[MontyDraftSourceValidator, SdkConnectorRuntime], reads: str,
) -> None:
    validator, runtime = sandbox
    source = _source(reads + f"""
@connector.tool(name="tasks", description="Read tasks.", input_schema={task_schema()!r})
async def tasks(*, configuration: dict[str, object], context: HttpContext, **arguments: object) -> dict[str, object]:
    return arguments
""")
    identifiers = await _deliver_both(database, validator, source)
    for identifier in identifiers:
        bundle = await DatabasePinnedSdkSourceReader(database).read_pinned_bundle(identifier)
        tool, = bundle.inventory.capabilities.tools
        assert tool.input_schema == task_schema()
        prepared = await prepare_sdk_bundle(runtime, bundle)
        assert prepared.manifest["tools"][0]["input_schema"] == task_schema()
        for invalid in invalid_tasks():
            with pytest.raises(SdkExecutionError, match="Invalid SDK tool arguments"):
                await runtime.invoke_tool(prepared, "tasks", {}, invalid)
        valid = task_arguments()
        assert await runtime.invoke_tool(prepared, "tasks", {}, valid) == valid


@pytest.mark.parametrize("declarations", ["", _TOOL + _TEMPLATE.replace("{book}", "{missing}")], ids=["empty", "malformed"])
async def test_neither_origin_submits_an_empty_or_partial_inventory(
    database: Database, sandbox: tuple[MontyDraftSourceValidator, SdkConnectorRuntime], declarations: str,
) -> None:
    validator, _ = sandbox
    source = _source(declarations)
    result = await reconcile_installed(database, InstalledSelection(1, (_PACKAGE,)), validator, _PackageReader(source))
    assert result is ReconcileResult.APPLIED
    assert await _submit(database, validator, source) is ManagedSubmissionInvalidRevision.INVALID_REVISION
    assert not await DatabaseManagedConnectorCatalogStore(database).list_connectors()


async def test_unsupported_sibling_prevents_mixed_delivery(
    database: Database, sandbox: tuple[MontyDraftSourceValidator, SdkConnectorRuntime],
) -> None:
    validator, _ = sandbox
    source = _source(_TOOL + _PROMPT.replace('name="view"', 'name="not/addressable"'))
    result = await reconcile_installed(database, InstalledSelection(1, (_PACKAGE,)), validator, _PackageReader(source))
    assert result is ReconcileResult.APPLIED
    with pytest.raises(UnsupportedManagedManifest):
        await _submit(database, validator, source)
    assert not await DatabaseManagedConnectorCatalogStore(database).list_connectors()
