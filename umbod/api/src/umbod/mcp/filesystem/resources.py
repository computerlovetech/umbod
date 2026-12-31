from typing import Any, Protocol
from uuid import UUID

import anyio
from fastmcp.exceptions import ResourceError
from fastmcp.resources import Resource, ResourceTemplate
from fastmcp.resources.base import ResourceContent, ResourceResult
from pydantic import PrivateAttr
from mcp.types import ResourceTemplate as SDKResourceTemplate

from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, NoFailureContext, report_application_failure
from umbod.core.filesystem.content import ContentDownload
from umbod.core.filesystem.errors import StorageFailure
from umbod.core.filesystem.ports import ByteStream
from umbod.core.signals import SignalPublisher
from umbod.mcp.connector_scope import current_request_connector_scope

from .errors import FILESYSTEM_ACCESS_DENIED, InvalidReadEncoding, ReadTooLarge, filesystem_resource_operation
from .nodes.links import FILE_RESOURCE_TEMPLATE, file_resource_uri
from .ports import ClosableByteStream, FilesystemCallerCapture, FilesystemServiceFactory


def ensure_resource_scope() -> None:
    if current_request_connector_scope():
        raise ResourceError(FILESYSTEM_ACCESS_DENIED)


async def close_stream(stream: ByteStream) -> None:
    if isinstance(stream, ClosableByteStream):
        with anyio.CancelScope(shield=True):
            await stream.aclose()


def _can_report_cleanup_error(error: BaseException) -> bool:
    if isinstance(error, BaseExceptionGroup):
        return all(_can_report_cleanup_error(nested) for nested in error.exceptions)
    return isinstance(error, (Exception, anyio.get_cancelled_exc_class()))


def _note_cleanup_diagnostic_failure(read_error: BaseException) -> None:
    attributes = BaseException.__getattribute__(read_error, "__dict__")
    notes = attributes.get("__notes__")
    previous = notes if type(notes) is list else []
    attributes["__notes__"] = [*previous, "Could not publish the MCP filesystem stream cleanup failure."]


async def _close_after_failed_read(
    stream: ByteStream, read_error: BaseException, application_failures: SignalPublisher[ApplicationFailure],
) -> None:
    try:
        await close_stream(stream)
    except BaseException as close_error:
        if not _can_report_cleanup_error(close_error):
            raise
        try:
            report_application_failure(
                application_failures, ApplicationFailureKind.MCP_FILESYSTEM_STREAM_CLOSE,
                close_error, NoFailureContext(),
            )
        except BaseException as diagnostic_error:
            if not _can_report_cleanup_error(diagnostic_error):
                raise
            _note_cleanup_diagnostic_failure(read_error)


async def bounded_content(
    download: ContentDownload, max_bytes: int, application_failures: SignalPublisher[ApplicationFailure],
) -> str | bytes:
    try:
        if download.size < 0:
            raise StorageFailure("Invalid stored content size")
        if download.size > max_bytes:
            raise ReadTooLarge()
        data = bytearray()
        async for chunk in download.data:
            if len(data) + len(chunk) > max_bytes:
                raise ReadTooLarge()
            data.extend(chunk)
        if len(data) != download.size:
            raise StorageFailure("Stored content size mismatch")
        result = resource_content(bytes(data), normalized_mime_type(download.node.metadata.content_type))
    except BaseException as read_error:
        await _close_after_failed_read(download.data, read_error, application_failures)
        raise
    else:
        await close_stream(download.data)
        return result


def normalized_mime_type(value: object) -> str:
    if not isinstance(value, str):
        return "application/octet-stream"
    normalized = value.split(";", 1)[0].strip().lower()
    if "/" not in normalized or any(character.isspace() for character in normalized):
        return "application/octet-stream"
    return normalized


def resource_content(data: bytes, mime_type: str) -> str | bytes:
    if mime_type.startswith("text/") or mime_type in {"application/json", "application/xml"} or mime_type.endswith(("+json", "+xml")):
        try:
            return data.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise InvalidReadEncoding() from None
    return data


class FilesystemFileResource(Resource):
    _callers: FilesystemCallerCapture = PrivateAttr()
    _services: FilesystemServiceFactory = PrivateAttr()
    _node_id: UUID = PrivateAttr()
    _origin: tuple[ResourceTemplate, Resource, UUID] = PrivateAttr()
    _application_failures: SignalPublisher[ApplicationFailure] = PrivateAttr()

    def __init__(
        self, node_id: UUID, callers: FilesystemCallerCapture, services: FilesystemServiceFactory,
        application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        super().__init__(
            uri=file_resource_uri(node_id), name="filesystem_file", mime_type="application/octet-stream",
            description=f"Current authorized file content, complete reads up to {services.read_max_bytes()} bytes.",
        )
        self._node_id = node_id
        self._callers = callers
        self._services = services
        self._application_failures = application_failures

    def issued_by(self, template: ResourceTemplate) -> bool:
        origin = getattr(self, "_origin", ())
        return (
            type(origin) is tuple and len(origin) == 3 and origin[0] is template and origin[1] is self
            and origin[2] is self._node_id and str(self.uri) == file_resource_uri(self._node_id)
        )

    async def read(self) -> ResourceResult:
        ensure_resource_scope()
        with filesystem_resource_operation():
            caller = self._callers.capture()
            content = self._services.content()
            download = await content.open_download(caller, self._node_id)
            data = await bounded_content(download, self._services.read_max_bytes(), self._application_failures)
            await content.require_current_read(caller, self._node_id, expected_revision=download.node.revision)
            mime_type = normalized_mime_type(download.node.metadata.content_type)
            return ResourceResult([ResourceContent(
                data, mime_type=mime_type,
                meta={"revision": download.node.revision, "size_bytes": download.size},
            )])


class FilesystemFileResourceTemplate(ResourceTemplate):
    _callers: FilesystemCallerCapture = PrivateAttr()
    _services: FilesystemServiceFactory = PrivateAttr()

    _application_failures: SignalPublisher[ApplicationFailure] = PrivateAttr()

    def __init__(
        self, callers: FilesystemCallerCapture, services: FilesystemServiceFactory,
        application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        super().__init__(
            name="filesystem_file", uri_template=FILE_RESOURCE_TEMPLATE,
            description=f"Current authorized file content, complete reads up to {services.read_max_bytes()} bytes.",
            mime_type="application/octet-stream",
            parameters={"type": "object", "properties": {"node_id": {"type": "string", "format": "uuid"}}, "required": ["node_id"]},
        )
        self._callers = callers
        self._services = services
        self._application_failures = application_failures

    def to_mcp_template(self, **overrides: Any) -> SDKResourceTemplate:
        return super().to_mcp_template(**{**overrides, "mimeType": None})

    async def create_resource(self, uri: str, params: dict[str, Any]) -> Resource:
        ensure_resource_scope()
        try:
            node_id = UUID(params["node_id"])
            if uri != file_resource_uri(node_id):
                raise ValueError()
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ResourceError("filesystem_invalid_read: Invalid file resource URI") from None
        resource = FilesystemFileResource(node_id, self._callers, self._services, self._application_failures)
        resource._origin = (self, resource, node_id)
        return resource


class ResourceTemplateRegistry(Protocol):
    def add_template(self, template: ResourceTemplate) -> ResourceTemplate: ...


def register_filesystem_resources(
    registry: ResourceTemplateRegistry, callers: FilesystemCallerCapture, services: FilesystemServiceFactory,
    application_failures: SignalPublisher[ApplicationFailure],
) -> FilesystemFileResourceTemplate:
    template = FilesystemFileResourceTemplate(callers, services, application_failures)
    registry.add_template(template)
    return template
