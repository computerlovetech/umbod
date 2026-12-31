from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Protocol

from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE
from fastmcp.apps.config import AppConfig, app_config_to_meta_dict
from fastmcp.exceptions import ResourceError, ToolError, ValidationError
from fastmcp.resources import Resource
from fastmcp.server.dependencies import get_context
from fastmcp.tools import InputRequiredToolResult, Tool, ToolResult
from mcp.types import TextContent
from pydantic import AnyUrl, ConfigDict, Field, JsonValue, PrivateAttr
from umbod_sdk.connectors.uploaded_file import UploadedFile

from umbod.core.connectors.sdk import SdkToolResult
from umbod.core.connectors.sdk.draft_validation.models import ValidatedToolSnapshot
from umbod.core.connectors.sdk.managed.runtime_projection import SdkCapabilityDescriptor
from umbod.core.connectors.sdk.managed.tool_names import SDK_PUBLIC_TOOL_PREFIX, sdk_public_tool_name
from umbod.core.invocation import ConnectorInvocationDenied
from umbod.core.responses import ToolResponseMetadataFactory
from umbod.mcp.connectors.file_app import StrictUploadedFilePayloadAdapter, UploadedFileWirePayload
from umbod.mcp.responses.adapter import AppControlToolResult, GuidedToolResponseAdapter
from umbod.proxies import Model
from umbod.standalone_assets import standalone_asset

from .code_names import UPLOAD_SUBMIT_PREFIX
from .responses import sdk_identity, sdk_output_schema, sdk_response_adapter, sdk_tool_response


UPLOAD_APP_BUNDLE = Path(__file__).parents[3] / "hosting/frontend_assets/connector-upload/index.html"
UPLOAD_URI_PREFIX = "ui://umbod-managed/"


class UploadVisibility(Protocol):
    def allows(self, descriptor: SdkCapabilityDescriptor) -> bool: ...


class UploadExecution(Protocol):
    async def check_access(self, descriptor: SdkCapabilityDescriptor) -> None: ...

    async def upload_ticket(self, descriptor: SdkCapabilityDescriptor) -> str: ...

    async def submit_upload(
        self, descriptor: SdkCapabilityDescriptor, ticket: str, file: UploadedFile,
    ) -> SdkToolResult | InputRequiredToolResult: ...


_Ticket = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$", repr=False)]


class _Picker(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    submit: str = Field(pattern="^" + UPLOAD_SUBMIT_PREFIX.replace(".", r"\.") + r"[0-9a-f]{64}$")
    ticket: _Ticket
    maximum_bytes: int = Field(gt=0)


class _Submission(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    ticket: _Ticket
    file: UploadedFileWirePayload


def _supports_uploads() -> bool:
    try:
        capabilities = get_context().session.client_capabilities
    except RuntimeError:
        return False
    if capabilities is None or not capabilities.extensions:
        return False
    ui = capabilities.extensions.get(UI_EXTENSION_ID)
    if not isinstance(ui, dict):
        return False
    mime_types = ui.get("mimeTypes")
    if not isinstance(mime_types, list) or UI_MIME_TYPE not in mime_types:
        return False
    asset = standalone_asset(UPLOAD_APP_BUNDLE)
    try:
        return asset.is_file() and asset.stat().st_size > 0
    except OSError:
        return False


def is_upload(descriptor: SdkCapabilityDescriptor) -> bool:
    declaration = descriptor.capability.declaration
    return isinstance(declaration, ValidatedToolSnapshot) and bool(declaration.upload)


@dataclass(slots=True)
class _Upload:
    descriptor: SdkCapabilityDescriptor
    visibility: UploadVisibility
    execution: UploadExecution
    response_factory: ToolResponseMetadataFactory
    converter: StrictUploadedFilePayloadAdapter
    maximum_bytes: int
    active: bool

    @property
    def name(self) -> str:
        return sdk_public_tool_name(
            self.descriptor.connector_id, self.descriptor.declared_connector_id, self.descriptor.capability.key,
        )

    @property
    def submit_name(self) -> str:
        identity = f"{SDK_PUBLIC_TOOL_PREFIX}{self.descriptor.connector_id.hex}.{self.descriptor.capability.key}"
        return UPLOAD_SUBMIT_PREFIX + sha256(identity.encode()).hexdigest()

    @property
    def uri(self) -> str:
        return f"{UPLOAD_URI_PREFIX}{self.descriptor.connector_id.hex}/{self.descriptor.capability.key}/index.html"

    def is_visible(self) -> bool:
        return self.active and self.visibility.allows(self.descriptor) and _supports_uploads()

    def require_visible(self) -> None:
        if not self.is_visible():
            raise ToolError("File upload is unavailable.")


class ManagedUploadResource(Resource):
    _upload: _Upload = PrivateAttr()

    def __init__(self, upload: _Upload) -> None:
        super().__init__(uri=AnyUrl(upload.uri), name=upload.name, mime_type=UI_MIME_TYPE)
        self._upload = upload

    def is_visible(self) -> bool:
        return self._upload.is_visible()

    async def read(self) -> str:
        if not self.is_visible():
            raise ResourceError("File upload is unavailable.")
        try:
            await self._upload.execution.check_access(self._upload.descriptor)
        except ConnectorInvocationDenied:
            raise ResourceError("File upload is unavailable.") from None
        if not self.is_visible():
            raise ResourceError("File upload is unavailable.")
        try:
            html = standalone_asset(UPLOAD_APP_BUNDLE).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            raise ResourceError("File upload is unavailable.") from None
        if not html:
            raise ResourceError("File upload is unavailable.")
        return html


class ManagedUploadTool(Tool):
    _upload: _Upload = PrivateAttr()
    _submit_only: bool = PrivateAttr()

    def __init__(self, upload: _Upload, *, submit: bool) -> None:
        if submit:
            name = upload.submit_name
            description = "Submit the selected file."
            parameters = _Submission.model_json_schema()
            config = AppConfig(visibility=["app"])
        else:
            name = upload.name
            description = upload.descriptor.capability.description + " Select one file in the app."
            parameters = {"type": "object", "properties": {}, "additionalProperties": False}
            config = AppConfig(resource_uri=upload.uri, visibility=["model"])
        super().__init__(
            name=name, title=upload.descriptor.capability.name, description=description, parameters=parameters,
            output_schema=sdk_output_schema(upload.descriptor) if submit else _Picker.model_json_schema(),
            meta={**sdk_identity(upload.descriptor), "ui": app_config_to_meta_dict(config)},
        )
        self._upload = upload
        self._submit_only = submit

    @property
    def exposure_identity(self) -> tuple[str, str]:
        ref = self._upload.descriptor.permission_ref
        return ref.connector_id, ref.capability_key

    def is_visible(self) -> bool:
        return self._upload.is_visible()

    async def run(self, arguments: dict[str, JsonValue]) -> ToolResult:
        adapter = sdk_response_adapter(self._upload.response_factory, self, self._upload.descriptor)

        async def invoke(_: dict[str, JsonValue]) -> ToolResult:
            self._upload.require_visible()
            if self._submit_only:
                return await self._submit(arguments, adapter)
            if arguments:
                raise ValidationError("The file picker takes no arguments.")
            return await self._picker()

        return await adapter.invoke(invoke, {})

    async def _picker(self) -> ToolResult:
        upload = self._upload
        ticket = await upload.execution.upload_ticket(upload.descriptor)
        upload.require_visible()
        picker = _Picker(submit=upload.submit_name, ticket=ticket, maximum_bytes=upload.maximum_bytes)
        return AppControlToolResult(
            content=[TextContent(type="text", text="Select a file in the app.")],
            structured_content=picker.model_dump(mode="json"),
        )

    async def _submit(self, arguments: dict[str, JsonValue], adapter: GuidedToolResponseAdapter) -> ToolResult:
        upload = self._upload
        try:
            request = _Submission.model_validate(arguments)
            file = upload.converter.convert(request.file)
        except ValueError:
            raise ValidationError("Invalid file submission.") from None
        result = await upload.execution.submit_upload(upload.descriptor, request.ticket, file)
        return sdk_tool_response(result, adapter)


class ManagedUploads:
    def __init__(
        self, descriptors: tuple[SdkCapabilityDescriptor, ...], visibility: UploadVisibility,
        execution: UploadExecution, response_factory: ToolResponseMetadataFactory, max_file_bytes: int,
    ) -> None:
        converter = StrictUploadedFilePayloadAdapter(max_file_bytes)
        self._tools: dict[str, ManagedUploadTool] = {}
        self._resources: dict[str, ManagedUploadResource] = {}
        self._uploads = tuple(
            _Upload(descriptor, visibility, execution, response_factory, converter, max_file_bytes, True)
            for descriptor in descriptors if is_upload(descriptor)
        )
        for upload in self._uploads:
            if upload.name in self._tools or upload.submit_name in self._tools or upload.uri in self._resources:
                raise ValueError("Ambiguous managed upload routes")
            self._tools[upload.name] = ManagedUploadTool(upload, submit=False)
            self._tools[upload.submit_name] = ManagedUploadTool(upload, submit=True)
            self._resources[upload.uri] = ManagedUploadResource(upload)

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(self._tools)

    @property
    def resource_uris(self) -> tuple[str, ...]:
        return tuple(self._resources)

    def matches(self, candidate: "ManagedUploads") -> bool:
        return {upload.uri: upload.descriptor for upload in self._uploads} == {
            upload.uri: upload.descriptor for upload in candidate._uploads
        }

    def retire(self) -> None:
        for upload in self._uploads:
            upload.active = False

    async def list_tools(self) -> tuple[Tool, ...]:
        return tuple(tool for tool in self._tools.values() if tool.is_visible())

    async def get_tool(self, name: str) -> Tool | None:
        tool = self._tools.get(name)
        return tool if tool is not None and tool.is_visible() else None

    async def list_resources(self) -> tuple[Resource, ...]:
        return tuple(resource for resource in self._resources.values() if resource.is_visible())

    async def get_resource(self, uri: str) -> Resource | None:
        resource = self._resources.get(str(uri))
        return resource if resource is not None and resource.is_visible() else None
