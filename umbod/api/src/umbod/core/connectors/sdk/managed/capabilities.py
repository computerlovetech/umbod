from dataclasses import dataclass
from typing import Self

from pydantic import ConfigDict, JsonValue, model_validator
from umbod_sdk.connectors.api.schema_policy import base_schema_supported

from umbod.core.capabilities.domain import CapabilityKind
from umbod.proxies import Model

from ..draft_validation.models import (
    DeclaredOutputSchema,
    ValidatedManifestSnapshot,
    ValidatedPromptSnapshot,
    ValidatedResourceSnapshot,
    ValidatedToolSnapshot,
)
from ..validation import json_snapshot
from .runtime_schema import capability_input_supported
from .tool_names import sdk_tool_is_addressable, sdk_tool_label


@dataclass(frozen=True, slots=True)
class ManagedCapability:
    kind: CapabilityKind
    key: str
    declaration: ValidatedToolSnapshot | ValidatedPromptSnapshot | ValidatedResourceSnapshot

    @property
    def declared_name(self) -> str:
        if isinstance(self.declaration, ValidatedToolSnapshot):
            return self.declaration.operation_name
        return self.declaration.name

    @property
    def name(self) -> str:
        return sdk_tool_label(self.declared_name) if self.kind == "tool" else self.declared_name

    @property
    def description(self) -> str:
        return self.declaration.description

    @property
    def input_schema(self) -> dict[str, JsonValue]:
        return self.declaration.input_schema


class ManagedCapabilities(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    tools: tuple[ValidatedToolSnapshot, ...]
    prompts: tuple[ValidatedPromptSnapshot, ...]
    resources: tuple[ValidatedResourceSnapshot, ...]
    connection_test: str
    connection_test_target: str

    @classmethod
    def from_manifest(cls, manifest: ValidatedManifestSnapshot) -> Self:
        values = manifest.model_dump(include=set(cls.model_fields))
        operation = manifest.connection_test
        target = manifest.http_operations.get(operation, {}).get("target") if operation else ""
        if operation and (not isinstance(target, str) or target not in manifest.http_targets):
            raise ValueError("Invalid connection test target")
        return cls.model_validate({**values, "connection_test_target": target})

    @property
    def direct_only(self) -> bool:
        return any(tool.upload for tool in self.tools)

    @property
    def entries(self) -> tuple[ManagedCapability, ...]:
        return (
            *(ManagedCapability("tool", tool.operation_name, tool) for tool in self.tools),
            *(ManagedCapability("prompt", prompt.name, prompt) for prompt in self.prompts),
            *(ManagedCapability(
                "resource_template" if "{" in resource.uri_template else "resource", resource.uri_template, resource,
            ) for resource in self.resources),
        )

    @property
    def identities(self) -> frozenset[tuple[CapabilityKind, str]]:
        return frozenset((entry.kind, entry.key) for entry in self.entries)

    @model_validator(mode="after")
    def validate_inventory(self) -> Self:
        if bool(self.connection_test) != bool(self.connection_test_target):
            raise ValueError("Incomplete connection test declaration")
        entries = self.entries
        if not entries or len(entries) != len(self.identities):
            raise ValueError("Expected distinct managed capabilities")
        handlers = {entry.declaration.handler_id for entry in entries}
        if len(handlers) != len(entries) or any(
            entry.declaration.handler_id != f"{entry.kind.removesuffix('_template')}:{entry.declared_name}"
            or not entry.declared_name.strip() or not entry.key.strip() or not entry.description.strip()
            for entry in entries
        ):
            raise ValueError("Invalid managed capability declaration")
        return self

    @property
    def supported(self) -> bool:
        return all(
            capability_input_supported(entry.declaration)
            and (entry.kind not in ("tool", "prompt") or sdk_tool_is_addressable(entry.key))
            for entry in self.entries
        ) and all(
            base_schema_supported(tool.output_schema.json_schema)
            for tool in self.tools if isinstance(tool.output_schema, DeclaredOutputSchema)
        )

    def matches(self, other: Self) -> bool:
        return json_snapshot(self.model_dump()) == json_snapshot(other.model_dump())
