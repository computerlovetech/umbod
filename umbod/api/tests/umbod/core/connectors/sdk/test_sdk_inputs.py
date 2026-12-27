from dataclasses import replace
from hashlib import sha256
from typing import Any, cast

import pytest
from pydantic import JsonValue
from umbod_sdk.connectors.uploaded_file import UploadedFile, create_uploaded_file

from tests.umbod.core.connectors.sdk.conftest import DocumentSandbox
from umbod.core.connectors.sdk import SdkConnectorRuntime, SdkExecutionError, SdkExecutionLimits
from umbod.core.connectors.sdk.source import SourceBundle, make_source
from umbod.core.connectors.sdk.targets import TargetRegistry


pytestmark = pytest.mark.asyncio


@pytest.fixture
def runtime(sandbox: DocumentSandbox) -> SdkConnectorRuntime:
    return SdkConnectorRuntime(sandbox, SdkExecutionLimits(2), TargetRegistry(), maximum_uploaded_file_bytes=6)


async def test_runtime_only_strings_keep_their_original_digest_without_draft_limits(
    runtime: SdkConnectorRuntime, sandbox: DocumentSandbox,
) -> None:
    source = "x" * 65537
    connector = await runtime.prepare(source)
    await runtime.check_configuration(connector, {"copies": 1})
    assert connector.source_sha256 == sha256(source.encode()).hexdigest()
    assert sandbox.sources == [source, source]


async def test_invalid_bundle_never_opens_a_guest_session(
    runtime: SdkConnectorRuntime, sandbox: DocumentSandbox,
) -> None:
    bundle = SourceBundle("documents", ())
    object.__setattr__(bundle, "files", (("os.py", "private"),))
    with pytest.raises(SdkExecutionError):
        await runtime.prepare(bundle)
    assert not sandbox.sources


@pytest.mark.parametrize("filename", ["helper.py", "message.txt"])
async def test_changed_files_block_configuration_and_upload_before_checkout(
    runtime: SdkConnectorRuntime, sandbox: DocumentSandbox, filename: str,
) -> None:
    source = make_source("documents", {filename: "original"})
    connector = await runtime.prepare(source)
    changed = replace(connector, source=make_source("documents", {filename: "replacement"}))
    with pytest.raises(SdkExecutionError, match="source changed"):
        await runtime.check_configuration(changed, {"copies": 1})
    file = create_uploaded_file("x", "image/gif", b"GIF89a")
    with pytest.raises(SdkExecutionError, match="source changed"):
        await runtime.invoke_upload(changed, "verify", {"copies": 1}, file)
    assert sandbox.sources == [source]
    assert not sandbox.calls


@pytest.mark.parametrize("maximum_bytes", [0, -1, True, 1.5])
async def test_runtime_requires_a_positive_integer_file_limit(sandbox: DocumentSandbox, maximum_bytes: object) -> None:
    with pytest.raises(ValueError, match="Invalid maximum uploaded file size"):
        SdkConnectorRuntime(
            sandbox, SdkExecutionLimits(2), TargetRegistry(), maximum_uploaded_file_bytes=cast(int, maximum_bytes),
        )


async def test_unknown_options_cannot_silently_leave_the_default_limit_in_use(sandbox: DocumentSandbox) -> None:
    options: dict[str, Any] = {"maximum_file_bytes": 6}
    with pytest.raises(TypeError, match="Unexpected SDK runtime option"):
        SdkConnectorRuntime(sandbox, SdkExecutionLimits(2), TargetRegistry(), **options)


@pytest.mark.parametrize("configuration", [
    {}, {"copies": 1.0}, {"copies": True}, {"copies": 0}, {"copies": 4}, {"copies": 2, "extra": 1},
    {"copies": 1, "ratio": float("inf")}, {"copies": 1, "enabled": 1}, {"copies": 1, "region": "x" * 1025},
])
async def test_invalid_settings_block_checks_and_handlers(
    runtime: SdkConnectorRuntime, sandbox: DocumentSandbox, configuration: dict[str, JsonValue],
) -> None:
    connector = await runtime.prepare("documents")
    with pytest.raises(SdkExecutionError, match="Invalid SDK configuration"):
        await runtime.check_configuration(connector, configuration)
    with pytest.raises(SdkExecutionError, match="Invalid SDK configuration"):
        await runtime.invoke_upload(connector, "verify", configuration, create_uploaded_file("x", "image/gif", b"GIF89a"))
    assert not sandbox.calls


async def test_valid_settings_preserve_offline_field_feedback(runtime: SdkConnectorRuntime) -> None:
    connector = await runtime.prepare("documents")
    result = await runtime.check_configuration(connector, {"copies": 2, "ratio": 1.5, "enabled": False})
    assert not result.valid
    assert result.field_messages == {"copies": "Check the number of copies."}


async def test_upload_at_configured_limit_is_separate_from_arguments(runtime: SdkConnectorRuntime) -> None:
    connector = await runtime.prepare("documents")
    connector.manifest["tools"][0].pop("upload")
    assert connector.direct_only
    file = create_uploaded_file("file.gif", "image/gif", b"GIF89a")
    assert await runtime.invoke_upload(connector, "verify", {"copies": 1}, file) == "GIF89a"


@pytest.mark.parametrize("file", [
    {"filename": "file.gif", "media_type": "image/gif", "size": 6, "data": b"GIF89a"},
    create_uploaded_file("../file.gif", "image/gif", b"GIF89a"),
    create_uploaded_file("file.gif", "image/gif", b"GIF89ab"),
    create_uploaded_file("file.gif", "image/gif", b""),
    create_uploaded_file("file.gif", "image/gif", b"wrong"),
    create_uploaded_file("file.gif", "text/plain", b"GIF89a"),
])
async def test_invalid_files_never_reach_the_handler(
    runtime: SdkConnectorRuntime, sandbox: DocumentSandbox, file: object,
) -> None:
    connector = await runtime.prepare("documents")
    with pytest.raises(SdkExecutionError, match="Invalid SDK upload"):
        await runtime.invoke_upload(connector, "verify", {"copies": 1}, cast(UploadedFile, file))
    assert not sandbox.calls


async def test_inconsistent_sdk_file_size_is_rejected(runtime: SdkConnectorRuntime, sandbox: DocumentSandbox) -> None:
    connector = await runtime.prepare("documents")
    file = create_uploaded_file("file.gif", "image/gif", b"GIF89a")
    object.__setattr__(file, "size", 5)
    with pytest.raises(SdkExecutionError, match="Invalid SDK upload"):
        await runtime.invoke_upload(connector, "verify", {"copies": 1}, file)
    assert not sandbox.calls


@pytest.mark.parametrize("version", [2, 3])
async def test_unprojected_manifest_fields_are_validated(
    runtime: SdkConnectorRuntime, sandbox: DocumentSandbox, version: int,
) -> None:
    sandbox.declaration["manifest_version"] = version
    if version == 2:
        del sandbox.declaration["prompts"], sandbox.declaration["resources"]
    else:
        sandbox.declaration["tools"][0]["direct_only"] = False
    with pytest.raises(SdkExecutionError, match="Invalid SDK connector manifest"):
        await runtime.prepare("documents")
