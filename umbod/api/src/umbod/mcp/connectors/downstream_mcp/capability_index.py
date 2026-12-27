from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError

from umbod.core.capabilities.tools.names import mangle_public_tool_name
from umbod.core.connectors.downstream_mcp.models import DiscoveredPrompt, DiscoveredResource, DiscoveredResourceTemplate
from umbod.core.connectors.downstream_mcp.stores import ToolCatalogFound

CollisionKind = Literal["prompt", "resource"]
CollisionEntryKind = Literal["prompt", "resource", "resource_template"]
CollisionOwner = tuple[CollisionEntryKind, str]


@dataclass(frozen=True)
class DownstreamCapabilityCollision:
    kind: CollisionKind
    identifier: str
    owners: tuple[CollisionOwner, ...]


@dataclass(frozen=True)
class IndexedDownstreamPrompt:
    connector_id: str
    capability: DiscoveredPrompt
    public_name: str


@dataclass(frozen=True)
class IndexedDownstreamResource:
    connector_id: str
    capability: DiscoveredResource


@dataclass(frozen=True)
class IndexedDownstreamResourceTemplate:
    connector_id: str
    capability: DiscoveredResourceTemplate


class DownstreamCapabilityIndex:

    def __init__(self, catalogs: Sequence[tuple[str, ToolCatalogFound]]) -> None:
        self._prompts = tuple(self._flatten_prompts(catalogs, strict=True))
        self._resources = self._flatten_resources(catalogs)
        self._templates = self._flatten_templates(catalogs)
        self._prompt_owners = self._owners((entry.public_name, 'prompt', entry.connector_id) for entry in self._prompts)
        self._resource_owners = self._resource_ownership(self._resources, self._templates)

    @classmethod
    def catalog_collisions(cls, catalogs: Sequence[tuple[str, ToolCatalogFound]]) -> Iterator[DownstreamCapabilityCollision]:
        prompt_owners = cls._owners(
            (entry.public_name, "prompt", entry.connector_id)
            for entry in cls._flatten_prompts(catalogs, strict=False)
        )
        resource_owners = cls._resource_ownership(cls._flatten_resources(catalogs), cls._flatten_templates(catalogs))
        grouped_owners: tuple[tuple[CollisionKind, dict[str, list[CollisionOwner]]], ...] = (
            ("prompt", prompt_owners), ("resource", resource_owners),
        )
        for kind, owners_by_identifier in grouped_owners:
            for identifier, owners in owners_by_identifier.items():
                if len(owners) > 1:
                    yield DownstreamCapabilityCollision(kind, identifier, tuple(owners))

    @staticmethod
    def _flatten_prompts(
        catalogs: Sequence[tuple[str, ToolCatalogFound]], *, strict: bool,
    ) -> Iterator[IndexedDownstreamPrompt]:
        for connector_id, catalog in catalogs:
            for prompt in catalog.snapshot.prompts:
                try:
                    public_name = mangle_public_tool_name(connector_id, prompt.name)
                except ValidationError:
                    if strict:
                        raise
                    continue
                yield IndexedDownstreamPrompt(connector_id, prompt, public_name)

    @classmethod
    def _resource_ownership(
        cls, resources: Iterable[IndexedDownstreamResource], templates: Iterable[IndexedDownstreamResourceTemplate],
    ) -> dict[str, list[CollisionOwner]]:
        return cls._owners(
            ((entry.capability.uri, "resource", entry.connector_id) for entry in resources),
            ((entry.capability.uri_template, "resource_template", entry.connector_id) for entry in templates),
        )

    @staticmethod
    def _flatten_resources(catalogs: Sequence[tuple[str, ToolCatalogFound]]) -> tuple[IndexedDownstreamResource, ...]:
        return tuple((IndexedDownstreamResource(connector_id=connector_id, capability=resource) for (connector_id, catalog) in catalogs for resource in catalog.snapshot.resources))

    @staticmethod
    def _flatten_templates(catalogs: Sequence[tuple[str, ToolCatalogFound]]) -> tuple[IndexedDownstreamResourceTemplate, ...]:
        return tuple((IndexedDownstreamResourceTemplate(connector_id=connector_id, capability=template) for (connector_id, catalog) in catalogs for template in catalog.snapshot.resource_templates))

    @staticmethod
    def _owners(*entries: Iterable[tuple[str, CollisionEntryKind, str]]) -> dict[str, list[CollisionOwner]]:
        owners: dict[str, list[CollisionOwner]] = {}
        for group in entries:
            for identifier, kind, connector_id in group:
                owners.setdefault(identifier, []).append((kind, connector_id))
        return owners

    @property
    def prompts(self) -> tuple[IndexedDownstreamPrompt, ...]:
        return tuple((entry for entry in self._prompts if len(self._prompt_owners[entry.public_name]) == 1))

    @property
    def resources(self) -> tuple[IndexedDownstreamResource, ...]:
        return tuple((entry for entry in self._resources if len(self._resource_owners[entry.capability.uri]) == 1))

    @property
    def resource_templates(self) -> tuple[IndexedDownstreamResourceTemplate, ...]:
        return tuple((entry for entry in self._templates if len(self._resource_owners[entry.capability.uri_template]) == 1))

    def downstream_projection(self) -> tuple[tuple[object, ...], tuple[object, ...]]:
        prompts = tuple(sorted(((entry.public_name, entry.capability.model_dump(mode='json')) for entry in self.prompts), key=repr))
        projected_resources = [('resource', entry.capability.model_dump(mode='json')) for entry in self.resources]
        projected_templates = [('template', entry.capability.model_dump(mode='json')) for entry in self.resource_templates]
        resources = tuple(sorted(projected_resources + projected_templates, key=repr))
        return (prompts, resources)
