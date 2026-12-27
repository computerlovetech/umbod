from collections.abc import Sequence
from re import fullmatch
from typing import TypedDict, Unpack
from uuid import UUID

from fastmcp import FastMCP
from fastmcp.prompts.base import Prompt
from fastmcp.resources import Resource, ResourceTemplate
from fastmcp.server.transforms import GetPromptNext, GetResourceNext, GetResourceTemplateNext, Transform
from fastmcp.utilities.versions import VersionSpec
from pydantic import JsonValue
from umbod_sdk.connectors.api.resource_uris import match_resource

from umbod.core.connectors.sdk.managed.tool_names import SDK_PUBLIC_TOOL_PREFIX

from .route_owners import ManagedRouteOwner, external_route_providers
from .uploads import UPLOAD_URI_PREFIX


_SCHEME = "umbod-managed"


def public_resource_uri(connector_id: UUID, original: str) -> str:
    return f"{_SCHEME}://{connector_id}/{original.replace('://', '/', 1)}"


def original_resource_uri(template: str, arguments: dict[str, JsonValue]) -> str:
    uri = template
    for name, value in arguments.items():
        if not isinstance(value, str):
            raise ValueError("Invalid managed resource arguments")
        uri = uri.replace("{" + name + "}", value)
    if match_resource(template, uri) != arguments:
        raise ValueError("Invalid managed resource arguments")
    return uri


def resource_arguments(connector_id: UUID, template: str, uri: str) -> dict[str, str] | None:
    scheme = template.partition("://")[0]
    prefix = public_resource_uri(connector_id, scheme + "://")
    if not uri.startswith(prefix):
        return None
    original = scheme + "://" + uri.removeprefix(prefix)
    return match_resource(template, original)


def _external_uri(uri: str) -> bool:
    scheme, separator, path = uri.partition(":")
    if not separator or not fullmatch(r"[A-Za-z][A-Za-z0-9+.\-]*", scheme):
        return False
    if scheme.lower() == "ui":
        authority = path.removeprefix("//").partition("/")[0]
        return bool(
            fullmatch(r"[A-Za-z0-9._\-]+", authority)
            and f"ui://{authority.lower()}/" != UPLOAD_URI_PREFIX
        )
    return scheme.lower() != _SCHEME


class _ReadLookup(TypedDict, total=False):
    version: VersionSpec | None


class _ExternalReadRoutes(Transform):
    async def list_prompts(self, prompts: Sequence[Prompt]) -> Sequence[Prompt]:
        return tuple(prompt for prompt in prompts if not prompt.name.startswith(SDK_PUBLIC_TOOL_PREFIX))

    async def get_prompt(
        self, name: str, call_next: GetPromptNext, **options: Unpack[_ReadLookup],
    ) -> Prompt | None:
        if name.startswith(SDK_PUBLIC_TOOL_PREFIX):
            return None
        prompt = await call_next(name, **options)
        return prompt if prompt is not None and not prompt.name.startswith(SDK_PUBLIC_TOOL_PREFIX) else None

    async def list_resources(self, resources: Sequence[Resource]) -> Sequence[Resource]:
        return tuple(resource for resource in resources if _external_uri(str(resource.uri)))

    async def get_resource(
        self, uri: str, call_next: GetResourceNext, **options: Unpack[_ReadLookup],
    ) -> Resource | None:
        if not _external_uri(uri):
            return None
        resource = await call_next(uri, **options)
        return resource if resource is not None and _external_uri(str(resource.uri)) else None

    async def list_resource_templates(self, templates: Sequence[ResourceTemplate]) -> Sequence[ResourceTemplate]:
        return tuple(template for template in templates if _external_uri(template.uri_template))

    async def get_resource_template(
        self, uri: str, call_next: GetResourceTemplateNext, **options: Unpack[_ReadLookup],
    ) -> ResourceTemplate | None:
        if not _external_uri(uri):
            return None
        template = await call_next(uri, **options)
        return template if template is not None and _external_uri(template.uri_template) else None


def reserve_managed_reads(server: FastMCP, managed: ManagedRouteOwner) -> None:
    for provider in external_route_providers(server, managed):
        provider.add_transform(_ExternalReadRoutes())
