from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import JsonValue, ValidationError
from pydantic_monty import (
    AsyncMonty,
    AsyncMontySession,
    MontyError,
    MountDir,
    ResourceLimits,
)

from umbod_sdk.connectors import UploadedFile
from umbod_sdk.connectors._mount import SDK_MOUNT_FILES as SDK_MOUNT_FILES
from umbod_sdk.connectors.api.handler_contract import HandlerPlan
from umbod_sdk.connectors.sandbox import materialize_sdk

from umbod.core.connectors.sdk import SdkFailureCode, SdkToolFailure
from umbod.core.connectors.sdk.draft_validation.models import validated_manifest_snapshot
from umbod.core.connectors.sdk.ports import (
    SdkExecutionError,
    SdkSession,
)
from umbod.core.connectors.sdk.source import ConnectorSource, InvalidConnectorSource, as_bundle
from umbod.core.connectors.sdk.targets import SandboxBindings
from umbod.core.connectors.sdk.validation import read_manifest

from .bindings import SDK_BOOTSTRAP, SDK_INVOKE, MontyBindings, export_manifest
from .handler_signatures import EntrySource, InvalidHandler, InvalidRegistry, entry_source
from .source_mount import SourceFeed, source_mount


_SDK_DIRECTORY = "/sdk"
SDK_LIMITS: ResourceLimits = {
    "max_feed_duration_secs": 5,
    "max_memory": 32_000_000,
    "max_recursion_depth": 128,
    "max_total_sleep_secs": 5,
}
_INJECT_UPLOAD = (
    "from umbod_sdk.connectors import UploadedFile as _UmbodUploadedFile\n"
    "_umbod_arguments[_umbod_parameter] = _UmbodUploadedFile(_umbod_filename, _umbod_media_type, _umbod_data)\n"
)
_EXPORT_TOOL_RESULT = (
    "from umbod_sdk.connectors._tool_result import _export_tool_result\n"
    "_export_tool_result(_umbod_result)"
)
_EXPORT_CONFIGURATION_CHECK = (
    "from umbod_sdk.connectors._check_result import _export_configuration_check_result\n"
    "_export_configuration_check_result(_umbod_result)"
)


@contextmanager
def sdk_mount() -> Iterator[MountDir]:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        materialize_sdk(root)
        with MountDir(
            host_path=root, virtual_path=_SDK_DIRECTORY, mode="read-only"
        ) as mount:
            yield mount


def discard_output(_stream: Literal["stdout", "stderr"], _text: str) -> None:
    return


async def bootstrap_sdk(session: AsyncMontySession, sdk_mount: MountDir) -> None:
    await session.feed_run(
        SDK_BOOTSTRAP,
        mount=sdk_mount,
        cwd=_SDK_DIRECTORY,
        print_callback=discard_output,
    )


class MontySdkSandbox:
    def __init__(self, pool: AsyncMonty, sdk_mount: MountDir, bindings: MontyBindings) -> None:
        self._pool = pool
        self._sdk_mount = sdk_mount
        self._bindings = bindings

    @asynccontextmanager
    async def open(
        self, source: ConnectorSource, bindings: SandboxBindings
    ) -> AsyncIterator[SdkSession]:
        modules = self._bindings.modules(bindings)
        try:
            bundle = as_bundle(source)
            with source_mount(bundle) as mount:
                async with self._pool.checkout(limits=SDK_LIMITS, external_modules=modules) as session:
                    await bootstrap_sdk(session, self._sdk_mount)
                    feed = SourceFeed(session, mount, discard_output)
                    loaded = entry_source(bundle.entry)
                    await feed(loaded.code, {})
                    yield _MontySdkSession(feed, loaded)
        except (MontyError, InvalidConnectorSource, OSError):
            raise SdkExecutionError("Could not load or release SDK connector session") from None


def _decode_tool_result(value: object) -> object:
    if type(value) is list and len(value) == 2 and type(value[0]) is str:
        tag, payload = value
        if tag == "success":
            return payload
        if tag == "failure" and type(payload) is str and payload in SdkFailureCode:
            return SdkToolFailure(SdkFailureCode(payload))
    raise SdkExecutionError("Invalid SDK tool result")


class _MontySdkSession:
    def __init__(self, feed: SourceFeed, source: EntrySource) -> None:
        self._run_source = feed
        self._source = source
        self._plans: dict[str, HandlerPlan] = {}

    async def manifest(self) -> object:
        self._plans.clear()
        try:
            raw, declared = await export_manifest(self._feed, self._source)
            snapshot = validated_manifest_snapshot(read_manifest(raw))
            self._plans = declared.plans(snapshot)
        except ValidationError:
            raise SdkExecutionError("Invalid SDK connector manifest") from None
        except InvalidHandler:
            raise SdkExecutionError("Invalid SDK handler signature") from None
        except InvalidRegistry:
            raise SdkExecutionError("SDK connector execution failed.") from None
        return raw

    def _inputs(self, handler_id: str, arguments: dict[str, JsonValue], upload: str) -> dict[str, object]:
        plan = self._plans.get(handler_id)
        if not plan or plan.upload != upload or arguments.keys() - {"configuration"} - set(plan.public):
            raise SdkExecutionError("SDK connector execution failed.")
        values = {**dict.fromkeys(plan.omitted_nulls), **arguments}
        if not plan.configuration:
            values.pop("configuration", None)
        return {"_umbod_handler_id": handler_id, "_umbod_arguments": values, "_umbod_context": plan.context}

    async def run(self, handler_id: str, arguments: dict[str, JsonValue]) -> object:
        inputs = self._inputs(handler_id, arguments, "")
        if handler_id.startswith(("prompt:", "resource:")):
            return await self._feed(SDK_INVOKE + "_umbod_result", inputs=inputs)
        return _decode_tool_result(await self._feed(SDK_INVOKE + _EXPORT_TOOL_RESULT, inputs=inputs))

    async def run_upload(
        self, handler_id: str, arguments: dict[str, JsonValue], parameter: str, file: UploadedFile,
    ) -> object:
        result = await self._feed(
            _INJECT_UPLOAD + SDK_INVOKE + _EXPORT_TOOL_RESULT,
            inputs={
                **self._inputs(handler_id, arguments, parameter),
                "_umbod_parameter": parameter,
                "_umbod_filename": file.filename,
                "_umbod_media_type": file.media_type,
                "_umbod_data": file.read(),
            },
        )
        return _decode_tool_result(result)

    async def run_configuration_check(self, handler_id: str, arguments: dict[str, JsonValue]) -> object:
        return await self._feed(
            SDK_INVOKE + _EXPORT_CONFIGURATION_CHECK,
            inputs=self._inputs(handler_id, arguments, ""),
        )

    async def _feed(self, code: str, inputs: dict[str, object]) -> object:
        try:
            return await self._run_source(code, inputs)
        except MontyError:
            raise SdkExecutionError(
                "SDK connector execution failed."
            ) from None
