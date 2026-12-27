from collections.abc import AsyncIterator
from importlib.machinery import SourceFileLoader
from json import dumps
from pathlib import Path
from sys import modules
from types import ModuleType

import pytest
import pytest_asyncio
from umbod_sdk.connectors.http import HttpContext
from umbod_sdk.connectors.uploaded_file import create_uploaded_file

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.connectors.portable.draft_validation import PortableDraftValidation
from umbod.core.connectors.portable.draft_validation.models import ValidatedSource, validated_manifest_snapshot
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, PortableConnectorDrafts,
)
from umbod.core.connectors.portable.managed import (
    DatabaseManagedConnectorStore, ManagedConnectorReceipt, PortableConnectorSubmit,
)
from umbod.core.connectors.portable.managed.pinned_source import DatabasePinnedPortableSourceReader
from umbod.core.connectors.portable.source import make_source, source_digest
from umbod.core.connectors.portable.targets import OFFLINE_HTTP
from umbod.core.persistence import Database
from umbod.infrastructure.portable_connectors import open_portable_draft_validator
from umbod.infrastructure.portable_connectors.installed_sources import read_installed_sources
from umbod.infrastructure.portable_connectors.offline import open_portable_tool_runtime


_AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://accounts.example", "author"))
_HELPER = """from pathlib import Path

def greet() -> str:
    return "Hej, " + Path("/bundle/message.txt").read_text()
"""
_FILES = {"local_greeting.py": _HELPER, "message.txt": "Søren!"}


@pytest.fixture
def entry() -> str:
    source = Path(__file__).with_name("fixtures").joinpath("hallo_world.py").read_text(encoding="utf-8")
    return source.replace(
        'if configuration.get("mode", "ready") == "ready":',
        'from local_greeting import greet\n    if configuration.get("mode", "ready") == "ready" and greet():',
    ).replace('return "Hallo, world!"', 'from local_greeting import greet\n    return greet()')


@pytest.fixture
def dist_info(tmp_path: Path, entry: str) -> Path:
    directory = tmp_path / "greeter"
    directory.mkdir()
    files = {"connector.py": entry, **_FILES}
    for name, content in files.items():
        (directory / name).write_bytes(content.encode("utf-8"))
    metadata = tmp_path / "greeter-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Metadata-Version: 2.1\nName: greeter\nVersion: 1.0\n", encoding="utf-8")
    descriptor = {"version": 1, "connectors": [{"directory": directory.name, "files": list(reversed(files))}]}
    (metadata / "umbod-sources.json").write_text(dumps(descriptor), encoding="utf-8")
    records = [f"{directory.name}/{name}" for name in files]
    records.extend(f"{metadata.name}/{name}" for name in ("METADATA", "umbod-sources.json", "RECORD"))
    (metadata / "RECORD").write_text("".join(f"{name},,\n" for name in records), encoding="utf-8")
    return metadata


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    persistence = await prepared_inmemory_runtime()
    try:
        yield persistence.database
    finally:
        await persistence.shutdown()


def _load_native(path: Path) -> ModuleType:
    module = ModuleType(path.stem)
    SourceFileLoader(path.stem, str(path)).exec_module(module)
    return module


@pytest.mark.asyncio
async def test_mixed_capabilities_match_cpython_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    directory = Path(__file__).with_name("fixtures") / "v3"
    entry_path = directory / "entry.py"
    helper_path = directory / "local_greeting.py"
    source = make_source(
        entry_path.read_text(encoding="utf-8"), {helper_path.name: helper_path.read_text(encoding="utf-8")},
    )
    with monkeypatch.context() as imports:
        imports.setitem(modules, helper_path.stem, _load_native(helper_path))
        native = _load_native(entry_path)

    manifest = native.connector.manifest()
    assert manifest["manifest_version"] == 3
    configuration: dict[str, object] = {"workspace": "Copenhagen", "enabled": True}
    document = create_uploaded_file("welcome.pdf", "application/pdf", b"%PDF-hello")

    async def offline(request: dict[str, object]) -> dict[str, object]:
        pytest.fail("Offline greeting attempted a request")

    context = HttpContext(dispatch=offline)
    expected = (
        await native.greet(configuration=configuration, context=context),
        await native.prompt(configuration=configuration, context=context, visitor="Sam"),
        await native.resource(configuration=configuration, context=context, visitor="Sam"),
        await native.inspect_document(configuration=configuration, context=context, document=document),
    )
    async with open_portable_tool_runtime() as runtime:
        prepared = await runtime.prepare(source)
        assert prepared.manifest == manifest
        for enabled in (True, False):
            settings = {**configuration, "enabled": enabled}
            native_check = await native.check(configuration=settings, context=context)
            checked = await runtime.check_configuration(prepared, settings)
            assert checked.valid == native_check.valid == enabled
            assert checked.field_messages == native_check.field_messages
        assert (
            await runtime.invoke_tool(prepared, "greet", configuration, {}, OFFLINE_HTTP),
            await runtime.render_prompt(prepared, "greet", configuration, {"visitor": "Sam"}, OFFLINE_HTTP),
            await runtime.read_resource(prepared, "welcome://local/Sam", configuration, OFFLINE_HTTP),
            await runtime.invoke_upload(prepared, "inspect", configuration, document, OFFLINE_HTTP),
        ) == expected


@pytest.mark.asyncio
async def test_installed_and_saved_sources_validate_and_execute_identically(
    database: Database, dist_info: Path, entry: str,
) -> None:
    installed, = read_installed_sources(dist_info)
    assert installed.directory == "greeter"
    drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
    receipt = await drafts.create(_AUTHOR, make_source(entry, _FILES))
    saved = await drafts.read_revision(_AUTHOR, receipt.draft_id, receipt.revision_id)
    assert saved.source == installed.source
    assert receipt.source_sha256 == source_digest(installed.source).hex()

    async with open_portable_draft_validator(max_processes=1, deadline_seconds=8) as validator:
        package = await validator.validate(installed.source)
        validation = PortableDraftValidation(drafts, validator, max_concurrent_validations=1)
        report = await validation.validate_revision(_AUTHOR, receipt.draft_id, receipt.revision_id)
        assert isinstance(package, ValidatedSource)
        assert package.checks.handler_imports == "passed" and not package.diagnostics
        assert report.outcome == package
        assert report.profile_id == validator.profile_id

    async with open_portable_tool_runtime() as runtime:
        packaged = await runtime.prepare(installed.source)
        authored = await runtime.prepare(saved.source)
        assert packaged.manifest_sha256 == authored.manifest_sha256
        for prepared in (packaged, authored):
            assert prepared.source_sha256 == receipt.source_sha256
            assert validated_manifest_snapshot(prepared.manifest) == package.manifest
            assert (await runtime.check_configuration(prepared, {})).valid
            assert await runtime.invoke_tool(prepared, "hallo_world", {}, {}, OFFLINE_HTTP) == "Hej, Søren!"


@pytest.mark.asyncio
@pytest.mark.parametrize(("filename", "replacement", "expected"), (
    ("message.txt", "Verden!", "Hej, Verden!"),
    ("local_greeting.py", _HELPER.replace("Hej", "Hallo"), "Hallo, Søren!"),
))
async def test_submitting_a_historical_revision_pins_its_files_instead_of_the_validated_head(
    database: Database, entry: str, filename: str, replacement: str, expected: str,
) -> None:
    drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
    original = await drafts.create(_AUTHOR, make_source(entry, _FILES))
    changed = make_source(entry, {**_FILES, filename: replacement})
    head = await drafts.save_revision(_AUTHOR, original.draft_id, original.revision_id, changed)
    assert isinstance(head, DraftReceipt)
    assert head.source_sha256 != original.source_sha256

    async with open_portable_draft_validator(max_processes=1, deadline_seconds=8) as validator:
        validation = PortableDraftValidation(drafts, validator, max_concurrent_validations=1)
        report = await validation.validate_revision(_AUTHOR, head.draft_id, head.revision_id)
        assert isinstance(report.outcome, ValidatedSource)
        submission = PortableConnectorSubmit(drafts, lambda: validation, DatabaseManagedConnectorStore(database))
        receipt = await submission.submit(_AUTHOR, original.draft_id, original.revision_id)
        assert isinstance(receipt, ManagedConnectorReceipt)

    pins = DatabasePinnedPortableSourceReader(database)
    pinned = await pins.read_pinned_bundle(receipt.connector_id)
    assert pinned.pin.revision == original
    assert pinned.pin.profile_id == report.profile_id
    current = await drafts.read_revision(_AUTHOR, head.draft_id, head.revision_id)
    async with open_portable_tool_runtime() as runtime:
        latest = await runtime.prepare(current.source)
        active = await runtime.prepare(pinned.source.source)
        assert latest.source_sha256 == head.source_sha256
        assert active.source_sha256 == original.source_sha256
        assert active.manifest_sha256 == latest.manifest_sha256
        assert await runtime.invoke_tool(latest, "hallo_world", {}, {}, OFFLINE_HTTP) == expected
        assert await runtime.invoke_tool(active, "hallo_world", {}, {}, OFFLINE_HTTP) == "Hej, Søren!"
