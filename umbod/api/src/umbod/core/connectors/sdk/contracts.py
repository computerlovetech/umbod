from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256
from json import loads
from typing import Any, Literal, NotRequired, TypedDict

from pydantic import JsonValue
from umbod_sdk.connectors.api.http_targets import SdkHttpTarget as SdkHttpTarget

from .source import ConnectorSource


class SdkFailureCode(StrEnum):
    INVALID_INPUT = "invalid_input"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    RATE_LIMITED = "rate_limited"
    PERMISSION_DENIED = "permission_denied"
    BUSINESS_RULE_REJECTED = "business_rule_rejected"


@dataclass(frozen=True, slots=True)
class SdkToolFailure:
    code: SdkFailureCode


type SdkToolResult = JsonValue | SdkToolFailure


class SdkCapability(TypedDict):
    handler_id: str
    description: str
    input_schema: dict[str, Any]


class SdkTool(SdkCapability):
    operation_name: str
    output_schema: NotRequired[dict[str, Any]]
    upload: NotRequired[str]


class SdkPrompt(SdkCapability):
    name: str


class SdkResource(SdkPrompt):
    uri_template: str


class SdkManifest(TypedDict):
    manifest_version: Literal[2, 3]
    connector_id: str
    display_name: str
    description: str
    capability_description: str
    configuration_schema: dict[str, Any]
    configuration_check_handler_id: str
    tools: list[SdkTool]
    prompts: NotRequired[list[SdkPrompt]]
    resources: NotRequired[list[SdkResource]]
    connection_test: NotRequired[str]
    http_targets: dict[str, str | SdkHttpTarget]
    http_operations: NotRequired[dict[str, dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class PreparedSdkConnector:
    source: ConnectorSource = field(repr=False)
    _source_digest: bytes = field(repr=False)
    _manifest_json: str = field(repr=False)

    @property
    def source_sha256(self) -> str:
        return self._source_digest.hex()

    @property
    def manifest_sha256(self) -> str:
        return sha256(self._manifest_json.encode("ascii")).hexdigest()

    @property
    def direct_only(self) -> bool:
        return any("upload" in tool for tool in self.manifest["tools"])

    @property
    def manifest(self) -> SdkManifest:
        return loads(self._manifest_json)


@dataclass(frozen=True, slots=True)
class SdkExecutionLimits:
    deadline_seconds: float
