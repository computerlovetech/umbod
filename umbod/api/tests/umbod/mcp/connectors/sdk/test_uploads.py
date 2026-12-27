from asyncio import gather, to_thread
from base64 import b64encode
from hashlib import sha256
from pathlib import Path
from re import fullmatch
from uuid import UUID, uuid4

import pytest
from fastmcp import Client, FastMCP
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE
from fastmcp.exceptions import ToolError
from fastmcp.resources import Resource
from fastmcp.server.providers.base import Provider
from fastmcp.tools import InputRequiredToolResult, Tool
from fastmcp.utilities.versions import VersionSpec
from mcp.client.extension import advertise
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ElicitRequest, ElicitRequestFormParams, ElicitResult, InputRequiredResult
from pydantic import JsonValue
from umbod_sdk.connectors.uploaded_file import UploadedFile

from umbod.core.connectors.sdk.draft_validation.models import DeclaredOutputSchema, ValidatedToolSnapshot
from umbod.core.connectors.sdk.managed.capabilities import ManagedCapability
from umbod.core.connectors.sdk.managed.runtime_projection import SdkCapabilityDescriptor
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.invocation import ConnectorInvocationDenied
from umbod.core.responses import ToolResponseMetadataFactory
from umbod.mcp.connectors.file_app import upload_evidence
from umbod.mcp.connectors.sdk.uploads import ManagedUploads


pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("upload_bundle")]
_DATA = b"%PDF-abc"
_ENCODED = b64encode(_DATA).decode("ascii")


def _payload() -> dict[str, JsonValue]:
    return {"name": "same.pdf", "type": "application/pdf", "size": len(_DATA), "data": _ENCODED}


def _descriptor() -> SdkCapabilityDescriptor:
    tool = ValidatedToolSnapshot(
        operation_name="scan", handler_id="tool:scan", description="{{ pending[0].data }}",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_schema=DeclaredOutputSchema(state="declared", json_schema={"type": "string"}), upload="authored_name",
    )
    return SdkCapabilityDescriptor(
        uuid4(), "scanner", "Scanner", ManagedCapability("tool", "scan", tool), "Scan PDFs", True, uuid4(),
    )


class _Access:
    def __init__(self) -> None:
        self.visible = True
        self.authorized = True
        self.ask = False
        self.caller = uuid4()
        self.checks = 0
        self.files: list[tuple[UUID, UploadedFile]] = []

    def allows(self, descriptor: SdkCapabilityDescriptor) -> bool:
        return self.visible

    async def check_access(self, descriptor: SdkCapabilityDescriptor) -> None:
        self.checks += 1
        if not self.authorized:
            raise ConnectorInvocationDenied("Denied")

    async def upload_ticket(self, descriptor: SdkCapabilityDescriptor) -> str:
        await self.check_access(descriptor)
        return sha256(f"{descriptor.connector_id}:{self.caller}".encode()).hexdigest()

    async def submit_upload(
        self, descriptor: SdkCapabilityDescriptor, ticket: str, file: UploadedFile,
    ) -> JsonValue | InputRequiredToolResult:
        if ticket != await self.upload_ticket(descriptor):
            raise ToolError("Stale")
        if self.ask:
            return InputRequiredToolResult(InputRequiredResult(
                request_state="opaque", input_requests={
                    "connector_approval": ElicitRequest(params=ElicitRequestFormParams(
                        message="Approve?", requested_schema={"type": "object", "properties": {}},
                    )),
                },
            ))
        self.files.append((descriptor.connector_id, file))
        return "ok"


class _Provider(Provider):
    def __init__(self, uploads: ManagedUploads) -> None:
        super().__init__()
        self.uploads = uploads

    async def _list_tools(self) -> tuple[Tool, ...]:
        return await self.uploads.list_tools()

    async def _get_tool(self, name: str, version: VersionSpec | None = None) -> Tool | None:
        return await self.uploads.get_tool(name)

    async def _list_resources(self) -> tuple[Resource, ...]:
        return await self.uploads.list_resources()

    async def _get_resource(self, uri: str, version: VersionSpec | None = None) -> Resource | None:
        return await self.uploads.get_resource(uri)


class _App:
    def __init__(self) -> None:
        self.access = _Access()
        self.first = _descriptor()
        self.other = _descriptor()
        self.uploads = ManagedUploads(
            (self.first, self.other), self.access, self.access, ToolResponseMetadataFactory("test", "current"), len(_DATA),
        )
        self.server = FastMCP("uploads")
        self.server.add_provider(_Provider(self.uploads))
        self.picker = sdk_public_tool_name(self.first.connector_id, "scanner", "scan")

    def client(self) -> Client:
        return Client(
            self.server, mode="legacy", cache=False,
            extensions=[advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]})],
        )


async def _open(client: Client, picker: str) -> tuple[str, str]:
    result = await client.call_tool(picker, {})
    assert result.structured_content is not None
    return result.structured_content["submit"], result.structured_content["ticket"]


async def test_missing_bundle_hides_all_routes_and_rejects_open_picker(upload_bundle: Path) -> None:
    app = _App()
    async with app.client() as client:
        submit, ticket = await _open(client, app.picker)
        await to_thread(upload_bundle.unlink)
        assert not await client.list_tools()
        assert not await client.list_resources()
        assert (await client.call_tool(app.picker, {}, raise_on_error=False)).is_error
        assert (await client.call_tool(submit, {"ticket": ticket, "file": _payload()}, raise_on_error=False)).is_error
        with pytest.raises(MCPError):
            await client.read_resource(app.uploads.resource_uris[0])
        assert not app.access.files


async def test_picker_resource_and_submit_require_negotiated_app_and_visible_grant() -> None:
    app = _App()
    async with Client(app.server, mode="legacy") as unsupported:
        assert not await unsupported.list_tools()
        assert not await unsupported.list_resources()
        assert (await unsupported.call_tool(app.picker, {}, raise_on_error=False)).is_error
    async with app.client() as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        resources = {str(resource.uri) for resource in await client.list_resources()}
        assert set(tools) == set(app.uploads.tool_names)
        assert resources == set(app.uploads.resource_uris)
        assert len(tools) == 4 and len(resources) == 2
        assert app.access.checks == 0
        picker = tools[app.picker]
        assert picker.input_schema["properties"] == {}
        assert picker.output_schema["additionalProperties"] is False
        assert set(picker.output_schema["required"]) == {"submit", "maximum_bytes", "ticket"}
        assert picker.meta["connector_id"] == app.first.permission_ref.connector_id
        assert picker.meta["operation_name"] == "scan"
        uri = picker.meta["ui"]["resourceUri"]
        assert uri in resources
        renderer, = await client.read_resource(uri)
        assert renderer.mime_type == UI_MIME_TYPE
        assert renderer.text == "<main>Select a file</main>"
        assert app.access.checks == 1
        app.access.visible = False
        assert not await client.list_tools()
        assert not await client.list_resources()
        assert (await client.call_tool(app.picker, {}, raise_on_error=False)).is_error


async def test_picker_submits_only_selected_bytes_at_cap_with_fixed_host_fields(caplog: pytest.LogCaptureFixture) -> None:
    app = _App()
    async with app.client() as client:
        opened = await client.call_tool(app.picker, {})
        payload = opened.structured_content
        assert payload is not None
        assert set(payload) == {"submit", "maximum_bytes", "ticket"}
        assert payload["maximum_bytes"] == len(_DATA)
        assert fullmatch(r"sdk-upload\.[0-9a-f]{64}", payload["submit"])
        assert fullmatch(r"[0-9a-f]{64}", payload["ticket"])
        assert payload["ticket"] not in repr(opened.content) + repr(opened.meta)
        backend = next(tool for tool in await client.list_tools() if tool.name == payload["submit"])
        assert backend.output_schema == {
            "type": "object", "properties": {"result": {"type": "string"}},
            "required": ["result"], "additionalProperties": False,
        }
        assert backend.meta["ui"]["visibility"] == ["app"]
        assert backend.meta["connector_id"] == app.first.permission_ref.connector_id
        assert backend.meta["operation_name"] == "scan"
        assert set(backend.input_schema["properties"]) == {"ticket", "file"}
        arguments = {"ticket": payload["ticket"], "file": _payload()}
        assert (await client.call_tool(app.picker, arguments, raise_on_error=False)).is_error
        assert not app.access.files
        result = await client.call_tool(backend.name, arguments)
        assert result.structured_content == {"result": "ok"}
        metadata = result.meta["computerlove.tech/umbod"]
        assert metadata["extensions"]["computerlove.tech/umbod/connector"] == {
            "schema_version": 1, "connector_id": app.first.permission_ref.connector_id, "operation_name": "scan",
        }
        assert payload["ticket"] not in repr(result) + caplog.text
        (identifier, file), = app.access.files
        assert identifier == app.first.connector_id
        assert file.read() == _DATA
        assert upload_evidence(file) == {
            "filename": "same.pdf", "size": len(_DATA), "media_type": "application/pdf", "sha256": sha256(_DATA).hexdigest(),
        }
        assert _ENCODED not in repr(result) + caplog.text


@pytest.mark.parametrize("invalid", [
    {"name": "../secret.pdf"}, {"type": "image/jpeg"}, {"size": 7}, {"size": "8"}, {"size": 0, "data": ""},
    {"data": "!!!!"}, {"data": _ENCODED[:-2] + "N="}, {"extra": _ENCODED},
    {"size": 9, "data": b64encode(_DATA + b"d").decode("ascii")},
])
async def test_invalid_upload_never_reaches_invocation_or_leaks_input(
    invalid: dict[str, JsonValue], caplog: pytest.LogCaptureFixture,
) -> None:
    app = _App()
    async with app.client() as client:
        name, ticket = await _open(client, app.picker)
        payload = _payload() | invalid
        result = await client.call_tool(name, {"ticket": ticket, "file": payload}, raise_on_error=False)
        assert result.is_error
        assert app.access.checks == 1
        assert not app.access.files
        assert _ENCODED not in repr(result) + caplog.text
        if payload["data"]:
            assert payload["data"] not in repr(result) + caplog.text


async def test_app_submit_preserves_modern_input_required_without_disclosing_the_file() -> None:
    app = _App()
    app.access.ask = True
    async with Client(
        app.server, extensions=[advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]})],
    ) as client:
        name, ticket = await _open(client, app.picker)
        result = await client.session.call_tool(name, {"ticket": ticket, "file": _payload()}, allow_input_required=True)
        assert isinstance(result, InputRequiredResult)
        assert result.request_state and result.request_state.startswith("v1.")
        assert _ENCODED not in repr(result)
        assert not app.access.files
        app.access.ask = False
        approval = {"connector_approval": ElicitResult(action="accept", content={"value": True})}
        changed = _payload() | {"data": b64encode(b"%PDF-xyz").decode("ascii")}
        with pytest.raises(MCPError, match="Invalid or expired requestState"):
            await client.session.call_tool(
                name, {"ticket": ticket, "file": changed}, request_state=result.request_state, input_responses=approval,
            )
        assert not app.access.files
        accepted = await client.session.call_tool(
            name, {"ticket": ticket, "file": _payload()}, request_state=result.request_state, input_responses=approval,
        )
        assert isinstance(accepted, CallToolResult) and accepted.structured_content == {"result": "ok"}
        assert [file.read() for _, file in app.access.files] == [_DATA]


async def test_parallel_submissions_keep_identically_named_files_request_local() -> None:
    app = _App()
    async with app.client() as client:
        first, ticket = await _open(client, app.picker)
        other, proof = await _open(client, sdk_public_tool_name(app.other.connector_id, "scanner", "scan"))
        changed = _payload() | {"data": b64encode(b"%PDF-xyz").decode("ascii")}
        await gather(
            client.call_tool(first, {"ticket": ticket, "file": _payload()}),
            client.call_tool(other, {"ticket": proof, "file": changed}),
        )
        assert {owner: file.read() for owner, file in app.access.files} == {
            app.first.connector_id: _DATA, app.other.connector_id: b"%PDF-xyz",
        }


async def test_missing_ticket_or_authored_payload_field_is_not_a_submission() -> None:
    app = _App()
    async with app.client() as client:
        backend, ticket = await _open(client, app.picker)
        for arguments in (
            {"file": _payload()}, {"authored_name": _payload(), "ticket": ticket},
            {"ticket": "A" * 64, "file": _payload()}, {"ticket": ticket[:-1], "file": _payload()},
            {"ticket": ticket, "file": _payload(), "extra": "value"},
        ):
            result = await client.call_tool(backend, arguments, raise_on_error=False)
            assert result.is_error
            assert _ENCODED not in repr(result)
        assert app.access.checks == 1
        assert not app.access.files


async def test_ticket_does_not_transfer_across_connectors_or_callers() -> None:
    app = _App()
    async with app.client() as client:
        name, ticket = await _open(client, app.picker)
        other, _ = await _open(client, sdk_public_tool_name(app.other.connector_id, "scanner", "scan"))
        arguments = {"ticket": ticket, "file": _payload()}
        assert (await client.call_tool(other, arguments, raise_on_error=False)).is_error
        app.access.caller = uuid4()
        assert (await client.call_tool(name, arguments, raise_on_error=False)).is_error
        assert not app.access.files


async def test_revocation_and_retirement_block_previously_discovered_routes() -> None:
    app = _App()
    async with app.client() as client:
        name, ticket = await _open(client, app.picker)
        arguments = {"ticket": ticket, "file": _payload()}
        app.access.authorized = False
        with pytest.raises(MCPError, match="unavailable"):
            await client.read_resource(app.uploads.resource_uris[0])
        assert (await client.call_tool(app.picker, {}, raise_on_error=False)).is_error
        assert (await client.call_tool(name, arguments, raise_on_error=False)).is_error
        app.uploads.retire()
        app.access.authorized = True
        assert not await client.list_tools()
        assert not await client.list_resources()
        assert (await client.call_tool(name, arguments, raise_on_error=False)).is_error
        assert not app.access.files
