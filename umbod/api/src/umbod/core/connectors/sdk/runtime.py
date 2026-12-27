from asyncio import get_running_loop, timeout_at
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from math import isfinite
from typing import TypedDict, Unpack

from pydantic import JsonValue
from umbod_sdk.connectors.api.resource_uris import match_resource
from umbod_sdk.connectors.api.settings import validate_settings, validate_settings_schema
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult
from umbod_sdk.connectors.uploaded_file import UploadedFile

from ..uploaded_file import DEFAULT_MAXIMUM_UPLOADED_FILE_BYTES, UploadMetadata
from .check_result import checked_configuration_result
from .connection_test import ConnectionTestAuthorization, ConnectionTestResult, probe_connection
from .contracts import (
    SdkCapability,
    SdkExecutionLimits,
    SdkManifest,
    SdkTool,
    SdkToolFailure,
    SdkToolResult,
    PreparedSdkConnector,
)
from .ports import SdkExecutionError, SdkExecutionTimeout, SdkOutputError, SdkSandbox, SdkSession
from .source import ConnectorSource, InvalidConnectorSource, source_digest
from .targets import InvocationBindings, SandboxBindings, TargetBinding, TargetRegistry
from .targets.read_policy import verified_read_bindings
from .validation import (
    check_manifest_handlers,
    checked_result,
    enforce_schema,
    manifest_snapshot,
    read_manifest,
    snapshot_object,
    tool_for,
    validated_arguments,
)


class _RuntimeOptions(TypedDict, total=False):
    maximum_uploaded_file_bytes: int


@dataclass(frozen=True, slots=True)
class _GuestCall:
    capability: SdkCapability
    configuration: dict[str, JsonValue]
    arguments: dict[str, JsonValue]

    def inputs(self, manifest: SdkManifest) -> dict[str, JsonValue]:
        configuration = _checked_configuration(manifest, self.configuration)
        kind = self.capability["handler_id"].partition(":")[0]
        failure = f"Invalid SDK {kind} arguments"
        arguments = validated_arguments(self.capability["input_schema"], self.arguments, failure)
        return {**arguments, "configuration": configuration}

    async def run(self, session: SdkSession, inputs: dict[str, JsonValue]) -> object:
        return await session.run(self.capability["handler_id"], inputs)


@dataclass(frozen=True, slots=True)
class _UploadCall(_GuestCall):
    parameter: str
    file: UploadedFile

    async def run(self, session: SdkSession, inputs: dict[str, JsonValue]) -> object:
        return await session.run_upload(self.capability["handler_id"], inputs, self.parameter, self.file)


class SdkConnectorRuntime:
    def __init__(
        self, sandbox: SdkSandbox, limits: SdkExecutionLimits, targets: TargetRegistry,
        **options: Unpack[_RuntimeOptions],
    ) -> None:
        if not isfinite(limits.deadline_seconds) or limits.deadline_seconds <= 0:
            raise ValueError("Invalid SDK execution limits")
        if options.keys() - _RuntimeOptions.__optional_keys__:
            raise TypeError("Unexpected SDK runtime option")
        maximum_uploaded_file_bytes = options.get("maximum_uploaded_file_bytes", DEFAULT_MAXIMUM_UPLOADED_FILE_BYTES)
        if type(maximum_uploaded_file_bytes) is not int or maximum_uploaded_file_bytes <= 0:
            raise ValueError("Invalid maximum uploaded file size")
        self._maximum_uploaded_file_bytes = maximum_uploaded_file_bytes
        self._sandbox = sandbox
        self._limits = limits
        self._targets = targets

    async def prepare(self, source: ConnectorSource) -> PreparedSdkConnector:
        async with self._deadline():
            digest = _source_digest(source)
            async with self._sandbox.open(source, InvocationBindings().sandbox) as session:
                manifest = read_manifest(await session.manifest())
                check_manifest_handlers(manifest)
            return PreparedSdkConnector(source, digest, manifest_snapshot(manifest))

    async def check_configuration(
        self, connector: PreparedSdkConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        async with self._deadline() as check_deadline:
            manifest = connector.manifest
            configuration = _checked_configuration(manifest, configuration)
            async with self._verified_session(connector, InvocationBindings().sandbox, check_deadline) as session:
                value = await session.run_configuration_check(
                    manifest["configuration_check_handler_id"], {"configuration": configuration},
                )
            return checked_configuration_result(value, manifest["configuration_schema"].get("properties", {}), configuration)

    async def invoke_tool(
        self,
        connector: PreparedSdkConnector,
        operation: str,
        configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue],
        *bindings: TargetBinding,
    ) -> SdkToolResult:
        async with self._deadline() as check_deadline:
            tool = tool_for(connector.manifest, operation)
            if "upload" in tool:
                raise SdkExecutionError("SDK tool requires a file")
            call = _GuestCall(tool, configuration, arguments)
            result = await self._invoke(connector, call, bindings, check_deadline)
            return _tool_result(tool, result)

    async def invoke_upload(
        self,
        connector: PreparedSdkConnector,
        operation: str,
        configuration: dict[str, JsonValue],
        file: UploadedFile,
        *bindings: TargetBinding,
    ) -> SdkToolResult:
        async with self._deadline() as check_deadline:
            tool = tool_for(connector.manifest, operation)
            if "upload" not in tool:
                raise SdkExecutionError("SDK tool does not accept a file")
            upload = _checked_upload(file, self._maximum_uploaded_file_bytes)
            call = _UploadCall(tool, configuration, {}, tool["upload"], upload)
            result = await self._invoke(connector, call, bindings, check_deadline)
            return _tool_result(tool, result)

    async def render_prompt(
        self,
        connector: PreparedSdkConnector,
        name: str,
        configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue],
        *bindings: TargetBinding,
    ) -> str:
        async with self._deadline() as check_deadline:
            for prompt in connector.manifest.get("prompts", []):
                if prompt["name"] == name:
                    call = _GuestCall(prompt, configuration, arguments)
                    reads = verified_read_bindings(bindings, connector)
                    result = await self._invoke(connector, call, reads, check_deadline)
                    value = _checked_output(result, "prompt")
                    if not isinstance(value, str):
                        raise SdkOutputError("Invalid SDK prompt output")
                    return value
            raise SdkExecutionError("Unknown SDK connector prompt")

    async def read_resource(
        self,
        connector: PreparedSdkConnector,
        uri: str,
        configuration: dict[str, JsonValue],
        *bindings: TargetBinding,
    ) -> JsonValue:
        async with self._deadline() as check_deadline:
            for resource in connector.manifest.get("resources", []):
                arguments = match_resource(resource["uri_template"], uri)
                if arguments is not None:
                    call = _GuestCall(resource, configuration, dict(arguments))
                    reads = verified_read_bindings(bindings, connector)
                    result = await self._invoke(connector, call, reads, check_deadline)
                    return _checked_output(result, "resource")
            raise SdkExecutionError("Unknown SDK connector resource")

    async def test_connection(
        self, connector: PreparedSdkConnector, authorization: ConnectionTestAuthorization,
    ) -> ConnectionTestResult:
        try:
            async with self._deadline() as check_deadline:
                async with self._verified_session(connector, InvocationBindings().sandbox, check_deadline):
                    return await probe_connection(connector, authorization, self._targets)
        except SdkExecutionError:
            return ConnectionTestResult.FAILED

    async def _invoke(
        self,
        connector: PreparedSdkConnector,
        call: _GuestCall,
        targets: tuple[TargetBinding, ...],
        check_deadline: Callable[[], None],
    ) -> object:
        manifest = connector.manifest
        inputs = call.inputs(manifest)
        bindings = InvocationBindings(*(bind(manifest) for bind in targets))
        async with self._verified_session(connector, bindings.sandbox, check_deadline) as session:
            try:
                async with bindings.activate(self._targets):
                    return await call.run(session, inputs)
            except ExceptionGroup as errors:
                if len(errors.exceptions) == 1 and isinstance(errors.exceptions[0], SdkExecutionError):
                    raise errors.exceptions[0] from None
                raise

    @asynccontextmanager
    async def _verified_session(
        self, connector: PreparedSdkConnector, bindings: SandboxBindings, check_deadline: Callable[[], None],
    ) -> AsyncIterator[SdkSession]:
        if type(connector) is not PreparedSdkConnector or _source_digest(connector.source) != connector._source_digest:
            raise SdkExecutionError("SDK connector source changed after preparation")
        check_deadline()
        async with self._sandbox.open(connector.source, bindings) as session:
            if manifest_snapshot(read_manifest(await session.manifest())) != connector._manifest_json:
                raise SdkExecutionError("SDK connector manifest changed after preparation")
            check_deadline()
            yield session

    @asynccontextmanager
    async def _deadline(self) -> AsyncIterator[Callable[[], None]]:
        clock = get_running_loop().time
        expires_at = clock() + self._limits.deadline_seconds
        deadline = timeout_at(expires_at)
        message = "SDK connector execution timed out"

        def check_deadline() -> None:
            if clock() >= expires_at:
                raise SdkExecutionTimeout(message)

        try:
            async with deadline:
                yield check_deadline
                check_deadline()
        except TimeoutError:
            if deadline.expired():
                raise SdkExecutionTimeout(message) from None
            raise SdkExecutionError(message) from None


def _source_digest(source: ConnectorSource) -> bytes:
    try:
        return source_digest(source)
    except InvalidConnectorSource:
        raise SdkExecutionError("Invalid SDK connector source") from None


def _uses_scalar_settings(manifest: SdkManifest) -> bool:
    if manifest["manifest_version"] == 3:
        return True
    try:
        validate_settings_schema(manifest["configuration_schema"])
    except ValueError:
        return False
    return True


def _checked_configuration(
    manifest: SdkManifest, configuration: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    failure = "Invalid SDK configuration"
    configuration = snapshot_object(configuration, failure)
    schema = manifest["configuration_schema"]
    if _uses_scalar_settings(manifest):
        try:
            validate_settings(schema, configuration)
        except ValueError:
            raise SdkExecutionError(failure) from None
    enforce_schema(schema, configuration, failure)
    return configuration


def _checked_upload(file: UploadedFile, maximum_bytes: int) -> UploadedFile:
    if type(file) is not UploadedFile:
        raise SdkExecutionError("Invalid SDK upload")
    try:
        metadata = UploadMetadata(file.filename, file.media_type, file.size)
        return metadata.decode(UploadedFile.read(file), maximum_bytes)
    except (ValueError, AttributeError):
        failure = SdkExecutionError("Invalid SDK upload")
    raise failure


def _checked_output(result: object, kind: str) -> JsonValue:
    try:
        return checked_result(result)
    except SdkExecutionError:
        failure = SdkOutputError(f"Invalid SDK {kind} output")
    raise failure


def _tool_result(tool: SdkTool, result: object) -> SdkToolResult:
    if isinstance(result, SdkToolFailure):
        return result
    try:
        value = checked_result(result)
        if "output_schema" in tool:
            enforce_schema(tool["output_schema"], value, "Invalid SDK tool output")
        return value
    except SdkExecutionError:
        failure = SdkOutputError("Invalid SDK tool output")
    raise failure
