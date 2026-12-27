from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from fastmcp.exceptions import PromptError, ResourceError
from fastmcp.prompts.base import Message, Prompt, PromptArgument, PromptResult
from fastmcp.resources import Resource, ResourceTemplate
from fastmcp.resources.base import ResourceContent, ResourceResult
from pydantic import AnyUrl, JsonValue
from umbod_sdk.connectors.api.resource_uris import validate_resource_templates

from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.connectors.sdk.ports import SdkExecutionError
from umbod.core.connectors.sdk.validation import checked_result, enforce_schema, json_snapshot, snapshot_object
from umbod.core.invocation.policy import ConnectorInvocationDenied

from .read_routes import public_resource_uri, resource_arguments

if TYPE_CHECKING:
    from umbod.core.connectors.sdk.managed.runtime_projection import SdkCapabilityDescriptor


class ReadVisibility(Protocol):
    def allows(self, descriptor: SdkCapabilityDescriptor) -> bool: ...


class ReadExecution(Protocol):
    async def check_access(self, descriptor: SdkCapabilityDescriptor) -> None: ...

    async def read(
        self, descriptor: SdkCapabilityDescriptor, arguments: dict[str, JsonValue],
    ) -> JsonValue: ...


@dataclass(frozen=True, slots=True)
class _Binding:
    descriptor: SdkCapabilityDescriptor
    visibility: ReadVisibility
    execution: ReadExecution

    @property
    def uri(self) -> str:
        return public_resource_uri(self.descriptor.connector_id, self.descriptor.capability.key)

    def match(self, uri: str) -> dict[str, str] | None:
        return resource_arguments(self.descriptor.connector_id, self.descriptor.capability.key, uri)

    def validate(self, arguments: object) -> dict[str, JsonValue]:
        failure = "Invalid managed read arguments"
        values = snapshot_object(arguments, failure)
        enforce_schema(self.descriptor.capability.input_schema, values, failure)
        return values

    async def invoke(self, arguments: object) -> JsonValue:
        values = self.validate(arguments)
        if not self.visibility.allows(self.descriptor):
            raise SdkExecutionError("Managed read unavailable")
        value = checked_result(await self.execution.read(self.descriptor, values))
        if isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise SdkExecutionError("Invalid managed read text") from None
        return value


class ManagedReadComponent:
    _binding: _Binding

    def is_visible(self) -> bool:
        return self._binding.visibility.allows(self._binding.descriptor)


class _ManagedPrompt(Prompt, ManagedReadComponent):
    def __init__(self, binding: _Binding) -> None:
        descriptor = binding.descriptor
        capability = descriptor.capability
        schema: dict[str, Any] = capability.input_schema
        required = schema.get("required", ())
        super().__init__(
            name=sdk_public_tool_name(descriptor.connector_id, descriptor.declared_connector_id, capability.key),
            description=capability.description,
            arguments=[
                PromptArgument(name=name, description=field.get("description"), required=name in required)
                for name, field in schema["properties"].items()
            ],
        )
        self._binding = binding

    async def render(self, arguments: object) -> PromptResult:
        try:
            value = await self._binding.invoke({} if arguments is None else arguments)
        except (SdkExecutionError, ConnectorInvocationDenied):
            raise PromptError("Managed prompt unavailable") from None
        if not isinstance(value, str):
            raise PromptError("Invalid managed prompt result")
        return PromptResult(messages=[Message(value, role="user")])


class _ManagedResource(Resource, ManagedReadComponent):
    def __init__(self, binding: _Binding, uri: str) -> None:
        capability = binding.descriptor.capability
        super().__init__(uri=AnyUrl(uri), name=capability.name, description=capability.description)
        self._binding = binding

    async def read(self) -> ResourceResult:
        arguments = self._binding.match(str(self.uri))
        if arguments is None:
            raise ResourceError("Invalid managed resource URI")
        try:
            value = await self._binding.invoke(arguments)
        except (SdkExecutionError, ConnectorInvocationDenied):
            raise ResourceError("Managed resource unavailable") from None
        if isinstance(value, str):
            content = ResourceContent(value, mime_type="text/plain")
        else:
            content = ResourceContent(json_snapshot(value), mime_type="application/json")
        return ResourceResult(contents=[content])


class _ManagedTemplate(ResourceTemplate, ManagedReadComponent):
    def __init__(self, binding: _Binding) -> None:
        capability = binding.descriptor.capability
        super().__init__(
            uri_template=binding.uri, name=capability.name, description=capability.description,
            parameters=deepcopy(capability.input_schema),
        )
        self._binding = binding

    def matches(self, uri: str) -> dict[str, str] | None:
        return self._binding.match(uri)

    async def create_resource(self, uri: str, params: dict[str, Any]) -> Resource:
        if not self.is_visible() or self.matches(uri) != params:
            raise ResourceError("Managed resource unavailable")
        try:
            self._binding.validate(params)
            await self._binding.execution.check_access(self._binding.descriptor)
        except (SdkExecutionError, ConnectorInvocationDenied):
            raise ResourceError("Managed resource unavailable") from None
        return _ManagedResource(self._binding, uri)


class ManagedReads:
    def __init__(
        self, descriptors: tuple[SdkCapabilityDescriptor, ...], visibility: ReadVisibility, execution: ReadExecution,
    ) -> None:
        self._prompts: dict[str, _ManagedPrompt] = {}
        self._resources: dict[str, _ManagedResource] = {}
        self._templates: list[_ManagedTemplate] = []
        routes: dict[str, list[dict[str, Any]]] = {}
        for descriptor in descriptors:
            capability = descriptor.capability
            binding = _Binding(descriptor, visibility, execution)
            if capability.kind == "prompt":
                prompt = _ManagedPrompt(binding)
                if prompt.name in self._prompts:
                    raise ValueError("Ambiguous managed prompt")
                self._prompts[prompt.name] = prompt
            elif capability.kind in {"resource", "resource_template"}:
                routes.setdefault(str(descriptor.connector_id), []).append(
                    {"uri_template": capability.key, "input_schema": capability.input_schema},
                )
                if capability.kind == "resource":
                    self._resources[binding.uri] = _ManagedResource(binding, binding.uri)
                else:
                    self._templates.append(_ManagedTemplate(binding))
        for declarations in routes.values():
            validate_resource_templates(declarations)

    async def list_prompts(self) -> Sequence[Prompt]:
        return tuple(prompt for prompt in self._prompts.values() if prompt.is_visible())

    async def get_prompt(self, name: str) -> Prompt | None:
        prompt = self._prompts.get(name)
        return prompt if prompt is not None and prompt.is_visible() else None

    async def list_resources(self) -> Sequence[Resource]:
        return tuple(resource for resource in self._resources.values() if resource.is_visible())

    async def get_resource(self, uri: str) -> Resource | None:
        resource = self._resources.get(uri)
        return resource if resource is not None and resource.is_visible() else None

    async def list_resource_templates(self) -> Sequence[ResourceTemplate]:
        return tuple(template for template in self._templates if template.is_visible())

    async def get_resource_template(self, uri: str) -> ResourceTemplate | None:
        for template in self._templates:
            if template.matches(uri) is not None:
                return template if template.is_visible() else None
        return None
