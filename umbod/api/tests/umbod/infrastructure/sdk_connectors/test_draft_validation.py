from asyncio import Event, create_subprocess_exec, create_task, wait_for
from asyncio.subprocess import Process
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from sys import executable
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import JsonValue
from pydantic_monty import AsyncMonty, MontyError

from umbod.core.connectors.sdk.draft_validation.ports import DraftValidatorStartupUnavailable
from umbod.infrastructure import sdk_connectors
from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.connectors.sdk.draft_validation import (
    DraftValidationReport,
    DraftValidationUnavailable,
    SdkDraftValidation,
    SourcePosition,
    ValidationChecks,
    ValidationOutcome,
)
from umbod.core.connectors.sdk.draft_validation.models import (
    AbsentOutputSchema, DeclaredOutputSchema, ValidatedManifestSnapshot, ValidatedSource, ValidatedToolSnapshot,
)
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, DraftRevisionNotFound, SdkConnectorDrafts,
)
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.infrastructure.sdk_connectors import MontyDraftSourceValidator, sdk_mount
from umbod.infrastructure.sdk_connectors import draft_validator
from umbod.infrastructure.sdk_connectors.handler_signatures import InvalidHandler, declarations, entry_source

pytestmark = pytest.mark.asyncio(loop_scope="module")

_FIXTURES = Path(__file__).with_name("fixtures")
_AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://accounts.example", "author"))
_OTHER_AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://accounts.example", "other"))


class _GatedValidator:
    def __init__(self) -> None:
        self.entered = Event()
        self.release = Event()
        self.sources: list[ConnectorSource] = []

    @property
    def profile_id(self) -> str:
        return "test-profile"

    async def validate(self, source: ConnectorSource) -> ValidationOutcome:
        self.sources.append(source)
        self.entered.set()
        await self.release.wait()
        return ValidationOutcome(
            "valid", ValidationChecks("passed", "passed", "passed", "not_checked"), (), False,
        )


@pytest_asyncio.fixture(loop_scope="module")
async def author_drafts() -> AsyncIterator[SdkConnectorDrafts]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield SdkConnectorDrafts(DatabaseDraftStore(runtime.database))
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def validator() -> AsyncIterator[MontyDraftSourceValidator]:
    with sdk_mount() as mount:
        async with AsyncMonty(max_processes=1) as pool:
            yield MontyDraftSourceValidator(pool, mount, 8)


@pytest.fixture
def validation(author_drafts: SdkConnectorDrafts, validator: MontyDraftSourceValidator) -> SdkDraftValidation:
    return SdkDraftValidation(author_drafts, validator, max_concurrent_validations=1)


@pytest.fixture
def connector_source() -> str:
    return (_FIXTURES / "issue_tracker.py").read_text(encoding="utf-8")


async def _validate(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, source: str
) -> DraftValidationReport:
    saved = await author_drafts.create(_AUTHOR, source)
    return await validation.validate_revision(_AUTHOR, saved.draft_id, saved.revision_id)


async def test_validation_reports_unavailable_load_import_and_keeps_source(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, connector_source: str,
) -> None:
    source = "\nimport requests\n" + connector_source
    report = await _validate(author_drafts, validation, source)
    diagnostic, = report.outcome.diagnostics

    assert report.outcome.status == "invalid"
    assert report.outcome.checks == ValidationChecks("failed", "not_checked", "not_checked", "not_checked")
    assert diagnostic.code == "import_unavailable"
    assert "`requests`" in diagnostic.message
    assert "HttpContext" in diagnostic.action
    assert diagnostic.positions == (SourcePosition(2, 1),)
    assert (await author_drafts.read_revision(_AUTHOR, report.draft_id, report.revision_id)).source == source


@pytest.mark.parametrize(
    "source, code", [("def invalid(:\n", "syntax_error"), ("raise ValueError('private source text')", "initialization_error")],
)
async def test_load_diagnostics_do_not_return_raw_errors(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, source: str, code: str,
) -> None:
    report = await _validate(author_drafts, validation, source)
    diagnostic, = report.outcome.diagnostics

    assert report.outcome.status == "invalid"
    assert diagnostic.code == code
    assert "private source text" not in repr(report)
    assert "def invalid" not in repr(report)


async def test_initialization_diagnostics_preserve_original_lines_after_declarations(
    validator: MontyDraftSourceValidator, connector_source: str,
) -> None:
    source = connector_source + "\nimport unavailable_module\n"
    outcome = await validator.validate(source)
    diagnostic, = outcome.diagnostics
    assert diagnostic.code == "import_unavailable"
    position, = diagnostic.positions
    assert source.splitlines()[position.line - 1] == "import unavailable_module"


async def test_successful_load_without_connector_fails_manifest(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation
) -> None:
    report = await _validate(author_drafts, validation, "other = 42")

    assert report.outcome.status == "invalid"
    assert report.outcome.checks == ValidationChecks("passed", "failed", "not_checked", "not_checked")
    assert report.outcome.diagnostics[0].code == "invalid_manifest"


async def test_invalid_json_schema_is_rejected_without_raw_payload(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, connector_source: str,
) -> None:
    source = connector_source.replace('"type": "string"', '"type": "private_invalid_schema_type"')
    report = await _validate(author_drafts, validation, source)

    assert report.outcome.status == "invalid"
    assert report.outcome.diagnostics[0].code == "invalid_manifest"
    assert "private_invalid_schema_type" not in repr(report)


async def test_deferred_import_warning_does_not_claim_a_handler_ran(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, connector_source: str,
) -> None:
    source = connector_source.replace("    result = await", "    import requests\n    result = await")
    report = await _validate(author_drafts, validation, source)

    assert report.outcome.status == "valid"
    assert report.outcome.checks == ValidationChecks("passed", "passed", "warnings", "not_checked")
    assert len(report.outcome.diagnostics) == 1
    warning = report.outcome.diagnostics[0]
    assert warning.severity == "warning"
    assert "requests" in warning.message
    assert warning.positions


async def test_unavailable_name_from_supported_module_is_an_advisory_warning(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, connector_source: str,
) -> None:
    source = connector_source.replace("    result = await", "    from json import missing_draft_export\n    result = await")
    report = await _validate(author_drafts, validation, source)

    assert report.outcome.status == "valid"
    assert report.outcome.checks.handler_execution == "not_checked"
    warning, = report.outcome.diagnostics
    assert warning.code == "handler_import_unavailable"
    assert "missing_draft_export" in warning.message


async def test_advisory_diagnostics_are_bounded_and_report_truncation(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, connector_source: str,
) -> None:
    imports = "".join(f"    import absent_draft_module_{index}\n" for index in range(21))
    source = connector_source + "\ndef deferred_imports():\n" + imports
    report = await _validate(author_drafts, validation, source)

    assert report.outcome.status == "valid"
    assert report.outcome.checks.handler_imports == "warnings"
    assert len(report.outcome.diagnostics) == 20
    assert report.outcome.diagnostics_truncated


async def test_validation_uses_saved_revision_and_never_invokes_handlers(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, connector_source: str,
) -> None:
    source = connector_source.replace("    result = await", '    import json\n    raise ValueError("not executed")\n    result = await')
    old = await author_drafts.create(_AUTHOR, source)
    revised = await author_drafts.save_revision(_AUTHOR, old.draft_id, old.revision_id, "import requests")
    assert isinstance(revised, DraftReceipt)

    report = await validation.validate_revision(_AUTHOR, old.draft_id, old.revision_id)

    assert report.revision_id == old.revision_id
    assert report.outcome.status == "valid"
    assert report.outcome.checks == ValidationChecks("passed", "passed", "passed", "not_checked")
    assert not report.outcome.diagnostics
    assert report.profile_id.startswith("sdk-monty-")


@pytest.mark.parametrize(
    "output_option, expected",
    [("", None), (", output_schema={}", {}), (', output_schema={"type": "array"}', {"type": "array"})],
)
async def test_output_schema_survives_offline_manifest_validation(
    validator: MontyDraftSourceValidator, connector_source: str, output_option: str, expected: dict[str, JsonValue] | None,
) -> None:
    source = connector_source.replace('input_schema={"type": "object"})', f'input_schema={{"type": "object"}}{output_option})')

    result = await validator.validate(source)

    assert isinstance(result, ValidatedSource)
    tool = next(tool for tool in result.manifest.tools if tool.operation_name == "read")
    output = AbsentOutputSchema(state="absent") if expected is None else DeclaredOutputSchema(state="declared", json_schema=expected)
    assert tool.output_schema == output
    assert validator.profile_id.endswith("-rules-7")


@pytest.mark.parametrize(
    ("output_schema", "expected_status"),
    [("None", "invalid"), ('{"properties": {1: {"type": "string"}}}', "invalid"), ('{"title": "x" * 70000}', "inconclusive")],
)
async def test_invalid_or_oversized_output_schema_is_not_silently_dropped(
    validator: MontyDraftSourceValidator, connector_source: str, output_schema: str, expected_status: str,
) -> None:
    source = connector_source.replace(
        'input_schema={"type": "object"})', f'input_schema={{"type": "object"}}, output_schema={output_schema})',
    )

    result = await validator.validate(source)

    assert not isinstance(result, ValidatedSource)
    assert result.status == expected_status


def _offline_handler_source(handler: str, signature: str) -> str:
    source = (_FIXTURES / "hallo_world.py").read_text(encoding="utf-8")
    return source.replace(
        f"async def {handler}(*, configuration: dict[str, str], context: HttpContext)",
        signature.format(handler=handler),
    )


@pytest.mark.parametrize("handler", ["check", "hallo_world"])
@pytest.mark.parametrize(
    "signature",
    [
        "def {handler}(*, unknown: str)",
        "async def {handler}(*args: object)",
        "async def {handler}(context: HttpContext, /)",
        "async def {handler}(*, configuration: dict[str, str], context: HttpContext, extra: str)",
    ],
    ids=["unknown", "variadic", "positional-only", "extra-required"],
)
async def test_draft_signatures_locate_incompatible_offline_handlers(handler: str, signature: str) -> None:
    source = _offline_handler_source(handler, signature)
    tool = ValidatedToolSnapshot(
        operation_name="hallo_world", handler_id="tool:hallo_world", upload="", description="Return a greeting.",
        input_schema={"type": "object", "additionalProperties": False},
        output_schema=DeclaredOutputSchema(state="declared", json_schema={"type": "string"}),
    )
    manifest = ValidatedManifestSnapshot(
        manifest_version=2, configuration_check_handler_id="configuration_check", connector_id="hallo_world", display_name="Hallo World", description="Returns a greeting.",
        capability_description="Greets the caller.", configuration_schema_json="{}", tools=(tool,), http_targets={},
    )

    with pytest.raises(InvalidHandler, match="Invalid SDK handler") as failure:
        declarations(entry_source(source).tree).plans(manifest)
    diagnostic = failure.value.diagnostic

    assert diagnostic.code == "invalid_handler_signature"
    position, = diagnostic.positions
    assert source.splitlines()[position.line - 1].startswith(signature.format(handler=handler))


@pytest.mark.parametrize(
    "handler, signature",
    [
        ("check", "def {handler}(*, configuration: dict[str, str], context: HttpContext)"),
        ("hallo_world", "def {handler}()"),
        ("check", "async def {handler}(*, configuration: dict[str, str])"),
        ("hallo_world", "async def {handler}(*, context: HttpContext)"),
    ],
    ids=["synchronous-check", "no-injections", "configuration-only", "context-only"],
)
async def test_draft_worker_accepts_requested_injections_without_execution(
    validator: MontyDraftSourceValidator, handler: str, signature: str,
) -> None:
    source = _offline_handler_source(handler, signature)

    result = await validator.validate(source)

    assert isinstance(result, ValidatedSource)
    assert result.checks == ValidationChecks("passed", "passed", "passed", "not_checked")


@pytest.mark.parametrize("options,signature", [
    ('parameters={"item": "Item."}', "item"),
    ('parameters={"unknown": "Item."}', "item: str"),
    ('parameters={"item": " "}', "item: str"),
    ('parameters={"item": "Item."}, input_schema={}', "item: str"),
    ('parameters={"item": "Item."}', "item: str | int"),
    ('parameters={"item": "Item."}', "item: str = 1"),
    ('parameters={"item": "Item."}', "item: str = str(1)"),
    ('parameters={"item": "Item."}', "item: list[str] = []"),
    ('parameters={}', "**kwargs: object"),
    ('input_schema={"type":"object","properties":{"item":{"type":"integer","default":1}}}', "item: int = 2"),
])
async def test_invalid_inference_produces_a_position_without_disclosing_options(
    validator: MontyDraftSourceValidator, connector_source: str, options: str, signature: str,
) -> None:
    source = connector_source.split("@connector.tool")[0] + f"""
@connector.tool(description="Private metadata", {options})
def query({signature}) -> object:
    raise RuntimeError("private")
"""
    result = await validator.validate(source)
    assert result.status == "invalid"
    diagnostic, = result.diagnostics
    assert diagnostic.code == "invalid_handler_signature"
    position, = diagnostic.positions
    assert source.splitlines()[position.line - 1].startswith("def query(")
    assert "Private metadata" not in repr(result)


async def test_draft_rejects_decorators_that_replace_the_registered_handler(
    validator: MontyDraftSourceValidator, connector_source: str,
) -> None:
    source = connector_source.replace(
        "@connector.configuration_check",
        "def replace_handler(handler: object) -> object:\n"
        "    async def replacement(*, configuration: dict) -> object:\n"
        "        return ConfigurationCheckResult.valid()\n"
        "    return replacement\n\n"
        "@connector.configuration_check\n@replace_handler",
    )

    result = await validator.validate(source)

    assert result.status == "invalid"
    assert result.diagnostics[0].code == "invalid_handler_signature"


async def test_http_draft_with_an_unknown_required_argument_reports_the_handler_without_executing_it(
    validator: MontyDraftSourceValidator, connector_source: str,
) -> None:
    source = connector_source.replace(
        "async def check(*, configuration: dict[str, str], context: HttpContext)",
        "async def check(*, configuration: dict[str, str], undeclared: str)",
    )

    result = await validator.validate(source)

    assert result.status == "invalid"
    diagnostic, = result.diagnostics
    assert diagnostic.code == "invalid_handler_signature"
    assert "context" in diagnostic.action
    assert source.splitlines()[diagnostic.positions[0].line - 1].startswith("async def check(")
    assert result.checks.handler_execution == "not_checked"


async def test_catalog_configuration_probe_is_valid_without_running_its_handlers(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation,
) -> None:
    source = (_FIXTURES / "configuration_probe.py").read_text(encoding="utf-8")

    report = await _validate(author_drafts, validation, source)

    assert report.outcome.status == "valid"
    assert report.outcome.checks.handler_execution == "not_checked"
    assert not report.outcome.diagnostics


@pytest.mark.parametrize(
    "fixture_name, targets",
    [("hallo_world.py", {}), ("issue_tracker.py", {"tracker": "Read and create project issues"})],
)
async def test_offline_manifest_validation_preserves_declared_http_targets(
    validator: MontyDraftSourceValidator, fixture_name: str, targets: dict[str, str],
) -> None:
    result = await validator.validate((_FIXTURES / fixture_name).read_text(encoding="utf-8"))

    assert isinstance(result, ValidatedSource)
    assert result.manifest.manifest_version == 2
    assert result.manifest.http_targets == targets
    assert result.manifest.http_operations == {}
    assert result.checks.handler_execution == "not_checked"


async def test_draft_reconstructs_named_operations_from_registered_options(validator: MontyDraftSourceValidator) -> None:
    source = (_FIXTURES / "items.py").read_text(encoding="utf-8")
    result = await validator.validate(source)

    assert isinstance(result, ValidatedSource)
    assert result.manifest.http_targets == {"api": "Manage items"}
    assert result.manifest.http_operations["change"]["target"] == "api"
    assert result.manifest.http_operations["change"]["method"] == "PATCH"
    assert result.checks.handler_execution == "not_checked"


def _extended_source() -> str:
    return (_FIXTURES / "hallo_world.py").read_text(encoding="utf-8").split("@connector.tool")[0] + """
schema = {"type": "object", "properties": {"item": {"type": "string"}}, "additionalProperties": False}

@connector.prompt(name="show", description="Show an item.", input_schema=schema)
async def show(*, configuration: dict, context: HttpContext, item: str = "") -> str:
    raise RuntimeError("offline")

@connector.resource("data://items/{item}", name="show", description="Read an item.", input_schema={**schema, "required": ["item"]})
async def read(*, configuration: dict, context: HttpContext, item: str) -> str:
    raise RuntimeError("offline")

@connector.tool(name="show", description="Show a document.", upload="document")
async def inspect(*, configuration: dict, context: HttpContext, document: object) -> str:
    raise RuntimeError("offline")
"""


async def test_offline_snapshot_keeps_all_capabilities_separate(validator: MontyDraftSourceValidator) -> None:
    source = _extended_source().replace(
        "http_targets={},",
        'http_targets={"api": "Read items"}, connection_test="ping", '
        'http_operations={"ping": {"target": "api", "method": "GET", "path": ["status"]}},',
    )
    result = await validator.validate(source)

    assert isinstance(result, ValidatedSource)
    assert result.manifest.manifest_version == 3
    assert result.manifest.connection_test == "ping"
    assert result.manifest.http_operations["ping"]["path"] == ["status"]
    tool, = result.manifest.tools
    prompt, = result.manifest.prompts
    resource, = result.manifest.resources
    assert (tool.operation_name, tool.upload) == ("show", "document")
    assert prompt.handler_id == "prompt:show"
    assert resource.handler_id == "resource:show"
    assert resource.uri_template == "data://items/{item}"
    assert result.checks.handler_execution == "not_checked"


@pytest.mark.parametrize("original, replacement", [
    ('item: str = ""', "item: str"),
    ("async def read(*,", "def read(*, missing: str,"),
    ("item: str)", "other: str)"),
    ("document: object", "**kwargs: object"),
    ("document: object", "document: object = None"),
])
async def test_draft_checks_each_extended_handler_signature(
    validator: MontyDraftSourceValidator, original: str, replacement: str,
) -> None:
    source = _extended_source().replace(original, replacement)
    result = await validator.validate(source)

    assert result.status == "invalid"
    diagnostic, = result.diagnostics
    assert diagnostic.code == "invalid_handler_signature"
    assert replacement in source.splitlines()[diagnostic.positions[0].line - 1]


@pytest.mark.parametrize("mutation", [
    "connector._prompts[0].function = None",
    "connector._prompts[0].function = read",
    "connector._check = show",
    "schema['properties']['item']['pattern'] = '(a+)+$'",
    "connector._resources[0].function = 42",
    "connector._resources[0].options['uri_template'] = 'data://items/..'",
    "connector._tools[0].options['input_schema'] = schema",
    "connector._connection_options['connection_test'] = 'undeclared'",
    "connector.configuration['properties']['api_token'] = {'type': 'string'}",
])
async def test_invalid_extended_records_cannot_hide_behind_instance_overrides(
    validator: MontyDraftSourceValidator, mutation: str,
) -> None:
    source = _extended_source() + """
export = connector.manifest()
connector.manifest = lambda: export
connector._handler = lambda handler_id: check
""" + mutation

    result = await validator.validate(source)

    assert result.status == "invalid"
    assert result.checks == ValidationChecks("passed", "failed", "not_checked", "not_checked")
    assert result.diagnostics[0].code == "invalid_manifest"


async def test_guest_cannot_substitute_target_normalization_during_snapshot(
    validator: MontyDraftSourceValidator, connector_source: str,
) -> None:
    result = await validator.validate(connector_source + """
from umbod_sdk.connectors import target_authoring, http_authoring
def substitute(value):
    return {"other": "Substituted"}
http_authoring().normalize = substitute
target_authoring().entries[0].normalize = substitute
""")

    assert isinstance(result, ValidatedSource)
    assert result.manifest.http_targets == {"tracker": "Read and create project issues"}


async def test_guest_cannot_extend_the_snapshot_option_allowlist(
    validator: MontyDraftSourceValidator, connector_source: str,
) -> None:
    result = await validator.validate(connector_source + """
from umbod_sdk.connectors import target_authoring
rules = target_authoring()
rules.fields = rules.fields + ("unregistered_targets",)
connector._target_options["unregistered_targets"] = {}
""")

    assert result.status == "invalid"
    assert result.checks.manifest == "failed"


@pytest.mark.parametrize("field", ["unregistered_targets", "configuration", "http_operations"])
async def test_draft_rejects_invalid_target_options_during_reconstruction(
    validator: MontyDraftSourceValidator, connector_source: str, field: str,
) -> None:
    source = connector_source + f"\nconnector._target_options['{field}'] = {{}}\n"
    result = await validator.validate(source)

    assert result.status == "invalid"
    assert result.checks.manifest == "failed"
    assert result.checks.handler_execution == "not_checked"


async def test_draft_rejects_an_operation_with_an_undeclared_target(validator: MontyDraftSourceValidator) -> None:
    source = (_FIXTURES / "items.py").read_text(encoding="utf-8").replace('"target": "api"', '"target": "other"')

    result = await validator.validate(source)

    assert result.status == "invalid"
    assert result.checks.manifest == "failed"
    assert result.checks.handler_execution == "not_checked"


async def test_validation_has_no_http_binding(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, connector_source: str,
) -> None:
    report = await _validate(author_drafts, validation, "from umbod_http_binding import dispatch\n" + connector_source)

    assert report.outcome.status == "invalid"
    assert report.outcome.diagnostics[0].code == "import_unavailable"


async def test_validation_has_no_host_data_mount(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, connector_source: str, tmp_path: Path,
) -> None:
    sentinel = tmp_path / "host-only.txt"
    sentinel.write_text("private contents", encoding="utf-8")
    source = f"from pathlib import Path\nPath({str(sentinel)!r}).read_text()\n" + connector_source
    report = await _validate(author_drafts, validation, source)

    assert report.outcome.status == "invalid"
    assert report.outcome.checks.load == "failed"
    assert "private contents" not in repr(report)
    assert str(sentinel) not in repr(report)


async def test_oversized_manifest_is_inconclusive(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, connector_source: str,
) -> None:
    source = connector_source.replace('description="Manage issues in the configured project."', 'description="x" * 70000')
    report = await _validate(author_drafts, validation, source)

    assert report.outcome.status == "inconclusive"
    assert report.outcome.checks.manifest == "not_checked"
    assert report.outcome.diagnostics[0].code == "validation_limit"


async def test_runtime_budget_exhaustion_is_inconclusive(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation,
) -> None:
    report = await _validate(author_drafts, validation, "def recurse():\n    return recurse()\nrecurse()\n")

    assert report.outcome.status == "inconclusive"
    assert report.outcome.diagnostics[0].code == "validation_limit"


async def test_manifest_inspection_does_not_call_an_authored_override(
    author_drafts: SdkConnectorDrafts, validation: SdkDraftValidation, connector_source: str,
) -> None:
    source = connector_source + (
        '\ndef authored_manifest():\n    raise RuntimeError("not executed")\nconnector.manifest = authored_manifest\n'
    )
    report = await _validate(author_drafts, validation, source)

    assert report.outcome.status == "valid"
    assert report.outcome.checks.manifest == "passed"


async def test_draft_rejects_an_impostor_with_a_real_declaration(
    validator: MontyDraftSourceValidator, connector_source: str,
) -> None:
    result = await validator.validate(connector_source + """
class Impostor:
    def __init__(self, original: object) -> None:
        self.id = original.id
        self.name = original.name
        self.description = original.description
        self.capability_description = original.capability_description
        self.configuration = original.configuration
        self._target_options = original._target_options
        self._connection_options = original._connection_options
        self._prompts = original._prompts
        self._resources = original._resources
        self._check = original._check
        self._tools = original._tools

connector = Impostor(connector)

def type(value: object) -> object:
    return Connector
""")

    assert result.status == "invalid"
    assert result.checks == ValidationChecks("passed", "failed", "not_checked", "not_checked")
    assert result.diagnostics[0].code == "invalid_manifest"


@pytest.mark.parametrize(
    "mutation",
    [
        "connector._check = None",
        "connector._check = 'not a handler'",
        "connector._tools[0].function = None",
        "connector._tools[1].function = 42",
    ],
)
async def test_draft_rejects_unresolved_handlers_despite_shadowed_lookup(
    validator: MontyDraftSourceValidator, connector_source: str, mutation: str,
) -> None:
    source = connector_source + """
def substitute(handler_id: str) -> object:
    return check

connector._handler = substitute
""" + mutation

    result = await validator.validate(source)

    assert result.status == "invalid"
    assert result.checks == ValidationChecks("passed", "failed", "not_checked", "not_checked")
    assert result.diagnostics[0].code == "invalid_manifest"


async def test_draft_ignores_shadowed_handler_lookup(
    validator: MontyDraftSourceValidator, connector_source: str,
) -> None:
    result = await validator.validate(connector_source + """
def reject_lookup(handler_id: str) -> object:
    raise RuntimeError("authored lookup must not run")

connector._handler = reject_lookup
""")

    assert isinstance(result, ValidatedSource)
    assert [tool.operation_name for tool in result.manifest.tools] == ["read", "create"]
    assert result.checks.handler_execution == "not_checked"


async def test_validation_deadline_kills_manifest_worker(
    author_drafts: SdkConnectorDrafts, connector_source: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workers: list[Process] = []

    async def start_slow_worker(*_command: str, **options: int) -> Process:
        worker = await create_subprocess_exec(executable, "-c", "from time import sleep; sleep(30)", **options)
        workers.append(worker)
        return worker

    monkeypatch.setattr(draft_validator, "create_subprocess_exec", start_slow_worker)
    with sdk_mount() as mount:
        async with AsyncMonty(max_processes=1) as pool:
            validation = SdkDraftValidation(author_drafts, MontyDraftSourceValidator(pool, mount, 0.5), 1)
            report = await _validate(author_drafts, validation, connector_source)

    assert report.outcome.status == "inconclusive"
    assert report.outcome.diagnostics[0].stage == "manifest"
    assert report.outcome.diagnostics[0].code == "validation_limit"
    worker, = workers
    assert worker.returncode not in (None, 0)


async def test_worker_unavailability_is_not_reported_as_invalid_author_source(author_drafts: SdkConnectorDrafts) -> None:
    with sdk_mount() as mount:
        pool = AsyncMonty(max_processes=1)
        async with pool:
            unstarted = MontyDraftSourceValidator(pool, mount, 8)
        validation = SdkDraftValidation(author_drafts, unstarted, 1)
        with pytest.raises(DraftValidationUnavailable, match="validator is unavailable"):
            await _validate(author_drafts, validation, "x = 42")


async def test_foreign_and_missing_revisions_do_not_start_validation(author_drafts: SdkConnectorDrafts) -> None:
    validator = _GatedValidator()
    validation = SdkDraftValidation(author_drafts, validator, 1)
    saved = await author_drafts.create(_AUTHOR, "source")
    foreign = await author_drafts.create(_OTHER_AUTHOR, "another draft")

    with pytest.raises(DraftRevisionNotFound):
        await validation.validate_revision(_OTHER_AUTHOR, saved.draft_id, foreign.revision_id)
    with pytest.raises(DraftRevisionNotFound):
        await validation.validate_revision(_AUTHOR, saved.draft_id, uuid4())
    assert not validator.sources


async def test_validation_rejects_excess_concurrency_without_queueing(author_drafts: SdkConnectorDrafts) -> None:
    validator = _GatedValidator()
    validation = SdkDraftValidation(author_drafts, validator, 1)
    saved = await author_drafts.create(_AUTHOR, "source")
    running = create_task(validation.validate_revision(_AUTHOR, saved.draft_id, saved.revision_id))
    try:
        await wait_for(validator.entered.wait(), timeout=2)
        with pytest.raises(DraftValidationUnavailable, match="validator is busy"):
            await validation.validate_revision(_AUTHOR, saved.draft_id, saved.revision_id)
    finally:
        validator.release.set()
        await running
    assert validator.sources == ["source"]


@pytest.mark.parametrize("failure_type", [OSError, MontyError, RuntimeError])
async def test_validator_startup_translates_private_pool_failures(
    monkeypatch: pytest.MonkeyPatch, failure_type: type[Exception],
) -> None:
    private_detail = "private validator startup diagnostics"

    @asynccontextmanager
    async def fail(*, max_processes: int) -> AsyncIterator[None]:
        assert max_processes == 1
        if failure_type is MontyError:
            async with AsyncMonty(max_processes=1) as pool, pool.checkout() as session:
                await session.feed_run(f"def invalid(  # {private_detail}")
        else:
            raise failure_type(private_detail)
        pytest.fail("the simulated pool must not open")
        yield

    monkeypatch.setattr(sdk_connectors, "AsyncMonty", fail)
    with pytest.raises(DraftValidatorStartupUnavailable) as raised:
        async with sdk_connectors.open_sdk_draft_validator(max_processes=1, deadline_seconds=8.0):
            pytest.fail("startup failure must prevent validator access")
    assert isinstance(raised.value.__cause__, failure_type)
    assert private_detail not in repr(raised.value)
