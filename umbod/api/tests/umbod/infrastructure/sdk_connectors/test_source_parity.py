import subprocess
from collections.abc import AsyncIterator
from importlib.machinery import SourceFileLoader
from json import dumps, loads
from pathlib import Path
from sys import modules
from types import ModuleType
from zipfile import ZipFile

import pytest
import pytest_asyncio
from umbod_sdk.connector_init import InitRequest, create_initializer
from umbod_sdk.connectors.http import HttpContext
from umbod_sdk.connectors.uploaded_file import create_uploaded_file

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.connectors.sdk.draft_validation import SdkDraftValidation
from umbod.core.connectors.sdk.draft_validation.models import ValidatedSource, validated_manifest_snapshot
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, SdkConnectorDrafts,
)
from umbod.core.connectors.sdk.managed import (
    DatabaseManagedConnectorStore, ManagedConnectorReceipt, SdkConnectorSubmit,
)
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.core.connectors.sdk.source import ConnectorSource, InvalidConnectorSource, make_source, source_digest
from umbod.core.connectors.sdk.targets import OFFLINE_HTTP
from umbod.core.persistence import Database
from umbod.infrastructure.sdk_connectors import open_sdk_draft_validator
from umbod.infrastructure.sdk_connectors.installed_sources import read_installed_sources, read_project_sources
from umbod.infrastructure.sdk_connectors.offline import open_sdk_tool_runtime


_AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://accounts.example", "author"))
_HELPER = """from pathlib import Path

def greet() -> str:
    return "Hej, " + Path("/bundle/message.txt").read_text()
"""
_FILES = {
    "local_greeting.py": _HELPER,
    "message.txt": "Søren!",
    "icon.svg": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/></svg>',
}


@pytest.fixture
def entry() -> str:
    source = Path(__file__).with_name("fixtures").joinpath("hallo_world.py").read_text(encoding="utf-8")
    return source.replace(
        'if configuration.get("mode", "ready") == "ready":',
        'from local_greeting import greet\n    if configuration.get("mode", "ready") == "ready" and greet():',
    ).replace('return "Hallo, world!"', 'from local_greeting import greet\n    return greet()')


@pytest.fixture
def project(tmp_path: Path, entry: str) -> Path:
    root = tmp_path.resolve() / "project"
    root.mkdir()
    (root / "pyproject.toml").write_text("""[project]
name = "greeter"
version = "1.0"
dependencies = ["umbod-sdk>=0.1.0"]

[build-system]
requires = ["hatchling>=1.27.0,<2"]
build-backend = "hatchling.build"
""")
    initializer = create_initializer()
    for name in ("greeter", "second"):
        initializer.apply(initializer.plan(InitRequest(str(root), name, name)))
    descriptor = root / "umbod-sources.json"
    document = loads(descriptor.read_bytes())
    for item in document["connectors"]:
        name = item["directory"]
        directory = root / "src" / name
        source = entry if name == "greeter" else entry.replace("hallo_world", "second")
        files = {"connector.py": source, **_FILES}
        for filename, content in files.items():
            (directory / filename).write_bytes(content.encode())
        item["files"] = list(reversed(files))
    descriptor.write_text(dumps(document))
    return root


@pytest.fixture
def dist_info(project: Path) -> Path:
    destination = project.parent / "wheels"
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(destination)], cwd=project, check=True, timeout=60,
    )
    wheel, = destination.glob("*.whl")
    unpacked = project.parent / "installed"
    with ZipFile(wheel) as archive:
        archive.extractall(unpacked)
    info, = unpacked.glob("*.dist-info")
    return info


@pytest.mark.parametrize("name", ["src", "src/greeter", "src/second/message.txt", "pyproject.toml", "umbod-sources.json"])
def test_project_never_follows_substituted_links(project: Path, name: str) -> None:
    path = project / name
    original = path.rename(project / "original")
    path.symlink_to(original)
    with pytest.raises(InvalidConnectorSource):
        read_project_sources(project)


@pytest.mark.parametrize("name", ["hatch.toml", "src/greeter/undeclared.py"])
def test_project_rejects_external_overrides_and_undeclared_wheel_files(project: Path, name: str) -> None:
    (project / name).write_bytes(b"")
    with pytest.raises(InvalidConnectorSource):
        read_project_sources(project)


def test_importable_project_sources_are_not_inspected(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(project / "src"))
    with pytest.raises(InvalidConnectorSource):
        read_project_sources(project)


def test_missing_wheel_asset_invalidates_entire_distribution(dist_info: Path) -> None:
    (dist_info.parent / "second/icon.svg").rename(dist_info.parent / "omitted.svg")
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(dist_info)


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    persistence = await prepared_inmemory_runtime()
    try:
        yield persistence.database
    finally:
        await persistence.shutdown()


def _load_cpython_module(path: Path) -> ModuleType:
    module = ModuleType(path.stem)
    SourceFileLoader(path.stem, str(path)).exec_module(module)
    return module


@pytest.mark.asyncio
async def test_monty_mixed_capabilities_match_cpython_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    directory = Path(__file__).with_name("fixtures") / "v3"
    entry_path = directory / "entry.py"
    helper_path = directory / "local_greeting.py"
    source = make_source(
        entry_path.read_text(encoding="utf-8"), {helper_path.name: helper_path.read_text(encoding="utf-8")},
    )
    with monkeypatch.context() as imports:
        imports.setitem(modules, helper_path.stem, _load_cpython_module(helper_path))
        cpython_entry = _load_cpython_module(entry_path)

    manifest = cpython_entry.connector.manifest()
    assert manifest["manifest_version"] == 3
    configuration: dict[str, object] = {"workspace": "Copenhagen", "enabled": True}
    document = create_uploaded_file("welcome.pdf", "application/pdf", b"%PDF-hello")

    async def offline(request: dict[str, object]) -> dict[str, object]:
        pytest.fail("Offline greeting attempted a request")

    context = HttpContext(dispatch=offline)
    expected = (
        await cpython_entry.greet(configuration=configuration, context=context),
        await cpython_entry.prompt(configuration=configuration, context=context, visitor="Sam"),
        await cpython_entry.resource(configuration=configuration, context=context, visitor="Sam"),
        await cpython_entry.inspect_document(configuration=configuration, context=context, document=document),
    )
    async with open_sdk_tool_runtime() as runtime:
        prepared = await runtime.prepare(source)
        assert prepared.manifest == manifest
        for enabled in (True, False):
            settings = {**configuration, "enabled": enabled}
            cpython_check = await cpython_entry.check(configuration=settings, context=context)
            checked = await runtime.check_configuration(prepared, settings)
            assert checked.valid == cpython_check.valid == enabled
            assert checked.field_messages == cpython_check.field_messages
        assert (
            await runtime.invoke_tool(prepared, "greet", configuration, {}, OFFLINE_HTTP),
            await runtime.render_prompt(prepared, "greet", configuration, {"visitor": "Sam"}, OFFLINE_HTTP),
            await runtime.read_resource(prepared, "welcome://local/Sam", configuration, OFFLINE_HTTP),
            await runtime.invoke_upload(prepared, "inspect", configuration, document, OFFLINE_HTTP),
        ) == expected


@pytest.mark.asyncio
async def test_installed_and_saved_sources_validate_and_execute_identically(
    database: Database, project: Path, dist_info: Path, entry: str,
) -> None:
    sources = read_installed_sources(dist_info)
    assert sources == read_project_sources(project)
    assert [item.directory for item in sources] == ["greeter", "second"]
    for installed, operation in zip(sources, ("hallo_world", "second"), strict=True):
        await _assert_delivery_parity(database, installed.source, entry.replace("hallo_world", operation), operation)


async def _assert_delivery_parity(database: Database, source: ConnectorSource, entry: str, operation: str) -> None:
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    receipt = await drafts.create(_AUTHOR, make_source(entry, _FILES))
    saved = await drafts.read_revision(_AUTHOR, receipt.draft_id, receipt.revision_id)
    assert saved.source == source
    assert receipt.source_sha256 == source_digest(source).hex()

    async with open_sdk_draft_validator(max_processes=1, deadline_seconds=8) as validator:
        package = await validator.validate(source)
        validation = SdkDraftValidation(drafts, validator, max_concurrent_validations=1)
        report = await validation.validate_revision(_AUTHOR, receipt.draft_id, receipt.revision_id)
        assert isinstance(package, ValidatedSource)
        assert package.checks.handler_imports == "passed" and not package.diagnostics
        assert report.outcome == package
        assert report.profile_id == validator.profile_id

    async with open_sdk_tool_runtime() as runtime:
        packaged = await runtime.prepare(source)
        authored = await runtime.prepare(saved.source)
        assert packaged.manifest_sha256 == authored.manifest_sha256
        for prepared in (packaged, authored):
            assert prepared.source_sha256 == receipt.source_sha256
            assert validated_manifest_snapshot(prepared.manifest) == package.manifest
            assert (await runtime.check_configuration(prepared, {})).valid
            assert await runtime.invoke_tool(prepared, operation, {}, {}, OFFLINE_HTTP) == "Hej, Søren!"


@pytest.mark.asyncio
@pytest.mark.parametrize(("filename", "replacement", "expected"), (
    ("message.txt", "Verden!", "Hej, Verden!"),
    ("local_greeting.py", _HELPER.replace("Hej", "Hallo"), "Hallo, Søren!"),
))
async def test_submitting_a_historical_revision_pins_its_files_instead_of_the_validated_head(
    database: Database, entry: str, filename: str, replacement: str, expected: str,
) -> None:
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    original = await drafts.create(_AUTHOR, make_source(entry, _FILES))
    changed = make_source(entry, {**_FILES, filename: replacement})
    head = await drafts.save_revision(_AUTHOR, original.draft_id, original.revision_id, changed)
    assert isinstance(head, DraftReceipt)
    assert head.source_sha256 != original.source_sha256

    async with open_sdk_draft_validator(max_processes=1, deadline_seconds=8) as validator:
        validation = SdkDraftValidation(drafts, validator, max_concurrent_validations=1)
        report = await validation.validate_revision(_AUTHOR, head.draft_id, head.revision_id)
        assert isinstance(report.outcome, ValidatedSource)
        submission = SdkConnectorSubmit(drafts, lambda: validation, DatabaseManagedConnectorStore(database))
        receipt = await submission.submit(_AUTHOR, original.draft_id, original.revision_id)
        assert isinstance(receipt, ManagedConnectorReceipt)

    pins = DatabasePinnedSdkSourceReader(database)
    pinned = await pins.read_pinned_bundle(receipt.connector_id)
    assert pinned.pin.revision == original
    assert pinned.pin.profile_id == report.profile_id
    current = await drafts.read_revision(_AUTHOR, head.draft_id, head.revision_id)
    async with open_sdk_tool_runtime() as runtime:
        latest = await runtime.prepare(current.source)
        active = await runtime.prepare(pinned.source.source)
        assert latest.source_sha256 == head.source_sha256
        assert active.source_sha256 == original.source_sha256
        assert active.manifest_sha256 == latest.manifest_sha256
        assert await runtime.invoke_tool(latest, "hallo_world", {}, {}, OFFLINE_HTTP) == expected
        assert await runtime.invoke_tool(active, "hallo_world", {}, {}, OFFLINE_HTTP) == "Hej, Søren!"
