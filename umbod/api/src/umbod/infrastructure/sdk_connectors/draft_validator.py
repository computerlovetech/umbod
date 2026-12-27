from asyncio import CancelledError, create_subprocess_exec, get_running_loop, timeout_at
from asyncio.subprocess import DEVNULL, PIPE
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from json import dumps
from math import isfinite
from pathlib import Path
from sys import executable

from pydantic_monty import (
    AsyncMonty,
    AsyncMontySession,
    CollectStreams,
    MontyConversionError,
    MontyCrashedError,
    MontyError,
    MontyRuntimeError,
    MontySyntaxError,
    MountDir,
    __version__,
)

from umbod.core.connectors.sdk.draft_validation import (
    DraftDiagnostic,
    DraftValidationUnavailable,
    SourcePosition,
    ValidationChecks,
    ValidationOutcome,
)
from umbod.core.connectors.sdk.draft_validation.models import (
    CheckStatus, DiagnosticStage, ValidatedManifestSnapshot, ValidatedSource, ValidationStatus,
)
from umbod.core.connectors.sdk.source import ConnectorSource, as_bundle
from .bindings import export_manifest
from .draft_imports import inspect_handler_imports, module_on_import_line
from .draft_manifest_worker import INVALID_MANIFEST_EXIT_CODE, MAX_MANIFEST_FRAME_BYTES
from .handler_signatures import EntrySource, InvalidHandler, InvalidRegistry, entry_source
from .sandbox import SDK_LIMITS, SDK_MOUNT_FILES, bootstrap_sdk
from .source_mount import SourceFeed, source_mount

_SOURCE_FEED = "<python-input-1>"
_MAX_MANIFEST_NODES = 2048
_MAX_MANIFEST_DEPTH = 20
_MAX_MANIFEST_TEXT = 64 * 1024
_MAX_GUEST_OUTPUT = 16 * 1024
_VALIDATION_RULES_VERSION = 7


@dataclass(slots=True)
class _ValidationProgress:
    load: CheckStatus
    manifest: CheckStatus
    stage: DiagnosticStage
    analysing_source: bool

    def result(
        self,
        status: ValidationStatus,
        diagnostics: tuple[DraftDiagnostic, ...],
        *,
        handler_imports: CheckStatus,
        truncated: bool,
    ) -> ValidationOutcome:
        return ValidationOutcome(
            status=status,
            checks=ValidationChecks(self.load, self.manifest, handler_imports, "not_checked"),
            diagnostics=diagnostics,
            diagnostics_truncated=truncated,
        )

    def stopped(self, diagnostic: DraftDiagnostic) -> ValidationOutcome:
        return self.result("inconclusive", (diagnostic,), handler_imports="not_checked", truncated=False)

    def invalid(self, diagnostic: DraftDiagnostic) -> ValidationOutcome:
        if diagnostic.stage == "load":
            self.load = "failed"
        if diagnostic.stage == "manifest":
            self.manifest = "failed"
        return self.result("invalid", (diagnostic,), handler_imports="not_checked", truncated=False)


class MontyDraftSourceValidator:
    def __init__(self, pool: AsyncMonty, sdk_mount: MountDir, deadline_seconds: float) -> None:
        if not isfinite(deadline_seconds) or deadline_seconds <= 0:
            raise ValueError("The validation deadline must be positive and finite")
        if sdk_mount.mode != "read-only" or sdk_mount.virtual_path != "/sdk":
            raise ValueError("Draft validation requires the read-only SDK mount")
        self._pool = pool
        self._mount = sdk_mount
        self._deadline_seconds = deadline_seconds
        self._profile_id = _profile_id(sdk_mount)

    @property
    def profile_id(self) -> str:
        return self._profile_id

    async def validate(self, source: ConnectorSource) -> ValidationOutcome:
        bundle = as_bundle(source)
        progress = _ValidationProgress("not_checked", "not_checked", "load", False)
        clock = get_running_loop().time
        expires_at = clock() + self._deadline_seconds
        deadline = timeout_at(expires_at)
        try:
            async with deadline:
                with source_mount(bundle) as mount:
                    new_feed = partial(SourceFeed, mount=mount, output=CollectStreams(max_bytes=_MAX_GUEST_OUTPUT))
                    result = await self._validate(bundle.entry, new_feed, progress, expires_at)
                if clock() >= expires_at:
                    return progress.stopped(_budget_diagnostic(progress.stage))
                return result
        except MontyRuntimeError as error:
            if progress.analysing_source and _is_runtime_limit(error):
                return progress.stopped(_budget_diagnostic(progress.stage))
            raise DraftValidationUnavailable("The draft validator is unavailable") from None
        except MontyCrashedError as error:
            if error.timed_out and progress.analysing_source:
                return progress.stopped(_budget_diagnostic(progress.stage))
            raise DraftValidationUnavailable("The draft validator is unavailable") from None
        except TimeoutError:
            if deadline.expired() and progress.analysing_source:
                return progress.stopped(_budget_diagnostic(progress.stage))
            raise DraftValidationUnavailable("The draft validator is unavailable") from None
        except (MontyError, OSError, RuntimeError, TypeError, ValueError):
            raise DraftValidationUnavailable("The draft validator is unavailable") from None

    async def _validate(
        self, source: str, new_feed: Callable[[AsyncMontySession], SourceFeed], progress: _ValidationProgress, expires_at: float,
    ) -> ValidationOutcome:
        async with self._pool.checkout(limits=SDK_LIMITS) as session:
            await bootstrap_sdk(session, self._mount)
            progress.analysing_source = True
            feed = new_feed(session)
            entry = entry_source(source)
            try:
                await feed(entry.code, {})
            except (MontySyntaxError, MontyRuntimeError) as error:
                return _source_failure(source, entry, error, progress)
            except MontyConversionError:
                return progress.invalid(_load_diagnostic("unsupported_runtime_value", ()))
            progress.load = "passed"
            progress.stage = "manifest"

            try:
                raw_manifest, declared = await export_manifest(feed, entry)
            except InvalidHandler as error:
                return progress.invalid(error.diagnostic)
            except MontyRuntimeError as error:
                if _is_runtime_limit(error):
                    return progress.stopped(_budget_diagnostic("manifest"))
                return progress.invalid(_invalid_manifest())
            except (MontyConversionError, InvalidRegistry):
                return progress.invalid(_invalid_manifest())
        if get_running_loop().time() >= expires_at:
            return progress.stopped(_budget_diagnostic("manifest"))
        try:
            if not _within_manifest_budget(raw_manifest):
                return progress.stopped(_budget_diagnostic("manifest"))
            payload = dumps(raw_manifest, allow_nan=False).encode("ascii")
        except (TypeError, ValueError):
            return progress.invalid(_invalid_manifest())
        snapshot = await _validate_manifest_frame(payload)
        if snapshot is None:
            return progress.invalid(_invalid_manifest())
        try:
            declared.plans(snapshot)
        except InvalidHandler as error:
            return progress.invalid(error.diagnostic)
        progress.manifest = "passed"
        if get_running_loop().time() >= expires_at:
            return progress.stopped(_budget_diagnostic("manifest"))

        progress.stage = "handler_imports"
        progress.analysing_source = False
        async with self._pool.checkout(limits=SDK_LIMITS) as session:
            await bootstrap_sdk(session, self._mount)
            progress.analysing_source = True
            warnings, truncated = await inspect_handler_imports(new_feed(session), source)
        return ValidatedSource(
            status="valid",
            checks=ValidationChecks(progress.load, progress.manifest, "warnings" if warnings or truncated else "passed", "not_checked"),
            diagnostics=warnings,
            diagnostics_truncated=truncated,
            manifest=snapshot,
        )


def _profile_id(mount: MountDir) -> str:
    connectors = Path(mount.host_path) / "umbod_sdk" / "connectors"
    digest = sha256()
    for name in SDK_MOUNT_FILES:
        digest.update(sha256((connectors / name).read_bytes()).digest())
    return f"sdk-monty-{__version__}-{digest.hexdigest()}-rules-{_VALIDATION_RULES_VERSION}"


async def _validate_manifest_frame(payload: bytes) -> ValidatedManifestSnapshot | None:
    worker = await create_subprocess_exec(
        executable, "-c",
        "from umbod.infrastructure.sdk_connectors.draft_manifest_worker import main; raise SystemExit(main())",
        stdin=PIPE, stdout=PIPE, stderr=DEVNULL,
    )
    try:
        frame, _ = await worker.communicate(payload)
    except CancelledError:
        worker.kill()
        await worker.wait()
        raise
    if worker.returncode == 0 and len(frame) <= MAX_MANIFEST_FRAME_BYTES:
        return ValidatedManifestSnapshot.model_validate_json(frame)
    if worker.returncode == INVALID_MANIFEST_EXIT_CODE:
        return None
    raise DraftValidationUnavailable("The draft validator is unavailable")


def _within_manifest_budget(raw: object) -> bool:
    pending = [(raw, 0)]
    remaining_nodes = _MAX_MANIFEST_NODES
    remaining_text = _MAX_MANIFEST_TEXT
    while pending:
        value, depth = pending.pop()
        remaining_nodes -= 1
        if remaining_nodes < 0 or depth > _MAX_MANIFEST_DEPTH:
            return False
        if isinstance(value, str):
            remaining_text -= len(value)
        elif isinstance(value, dict):
            if 2 * len(value) > remaining_nodes - len(pending):
                return False
            for key, child in value.items():
                if not isinstance(key, str):
                    raise ValueError("Expected a JSON object key")
                pending.extend(((key, depth + 1), (child, depth + 1)))
        elif isinstance(value, list):
            if len(value) > remaining_nodes - len(pending):
                return False
            pending.extend((child, depth + 1) for child in value)
        elif value is not None and type(value) not in {bool, int, float}:
            raise ValueError("Expected a JSON value")
        if remaining_text < 0:
            return False
    return True


def _source_failure(
    source: str, entry: EntrySource, error: MontyRuntimeError | MontySyntaxError, progress: _ValidationProgress
) -> ValidationOutcome:
    positions = _source_position(entry, error)
    if isinstance(error, MontySyntaxError):
        return progress.invalid(_load_diagnostic("syntax_error", positions))
    problem = error.exception()
    if _is_runtime_limit(error):
        return progress.stopped(_budget_diagnostic("load"))
    if isinstance(problem, ImportError):
        module = module_on_import_line(source, positions[0].line) if positions else ""
        return progress.invalid(_import_diagnostic(module, positions))
    if isinstance(problem, NotImplementedError):
        return progress.invalid(_load_diagnostic("unsupported_runtime_feature", positions))
    return progress.invalid(_load_diagnostic("initialization_error", positions))


def _source_position(entry: EntrySource, error: MontyRuntimeError | MontySyntaxError) -> tuple[SourcePosition, ...]:
    for frame in reversed(error.traceback()):
        if frame.filename == _SOURCE_FEED and 1 <= frame.line <= len(entry.original_lines) and frame.column > 0:
            return (SourcePosition(entry.original_lines[frame.line - 1], frame.column),)
    return ()


def _is_runtime_limit(error: MontyRuntimeError) -> bool:
    return isinstance(error.exception(), (TimeoutError, MemoryError, RecursionError))


def _load_diagnostic(code: str, positions: tuple[SourcePosition, ...]) -> DraftDiagnostic:
    messages = {
        "syntax_error": ("Monty could not parse the connector source", "Correct the syntax near the reported line."),
        "unsupported_runtime_value": ("Monty could not export the initialization result", "Remove the module-level result."),
        "unsupported_runtime_feature": ("The connector used an operation Monty does not support", "Use a supported SDK operation."),
        "initialization_error": ("The connector raised an error while loading", "Check the module-level code near the reported line."),
    }
    message, action = messages[code]
    return DraftDiagnostic(code, "load", "error", message, action, positions)


def _import_diagnostic(module: str, positions: tuple[SourcePosition, ...]) -> DraftDiagnostic:
    message = f"Monty could not import `{module}`" if module else "Monty could not complete an import"
    action = "Use the SDK's HttpContext for HTTP." if module in {"requests", "httpx", "httpx2", "aiohttp"} else (
        "Use a module and names available in the selected SDK runtime profile."
    )
    return DraftDiagnostic("import_unavailable", "load", "error", message, action, positions)


def _invalid_manifest() -> DraftDiagnostic:
    return DraftDiagnostic(
        "invalid_manifest", "manifest", "error", "The connector did not export a valid SDK manifest",
        "Define a module-level SDK connector with an explicit configuration schema, a check, and at least one tool, prompt or resource.", (),
    )


def _budget_diagnostic(stage: DiagnosticStage) -> DraftDiagnostic:
    return DraftDiagnostic(
        "validation_limit", stage, "warning", "Validation stopped at a runtime or document limit",
        "Reduce module-level work or simplify the manifest and validate the revision again.", (),
    )
