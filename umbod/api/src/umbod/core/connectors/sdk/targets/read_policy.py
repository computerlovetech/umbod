from dataclasses import dataclass

from pydantic import ConfigDict, Field, field_validator
from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, HttpTransport, RawHttpResponse
from umbod_sdk.connectors.declaration import is_http_target_id

from umbod.proxies import Model

from ..contracts import SdkManifest, PreparedSdkConnector
from .bindings import TargetBinding, TargetCall
from .http import HTTP, OFFLINE_HTTP, HttpBinding, HttpDispatch, HttpTargetInvocation
from .origin import canonical_http_origin


class ReadOperation(Model):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)

    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    operation_id: str
    target_id: str
    origin: str

    @field_validator("operation_id", "target_id")
    @classmethod
    def validate_identifier(cls, value: str) -> str:
        if not is_http_target_id(value):
            raise ValueError("Invalid connector read identifier")
        return value

    @field_validator("origin")
    @classmethod
    def validate_origin(cls, value: str) -> str:
        if canonical_http_origin(value) != value:
            raise ValueError("Expected canonical connector read origin")
        return value


type ReadPolicy = frozenset[ReadOperation]


@dataclass(frozen=True, slots=True)
class _ReadTransport:
    transport: HttpTransport

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        if type(request) is not HttpRequest or request.method != "GET":
            raise HttpPolicyDenied("Expected a bodyless read")
        return await self.transport.send(request)


@dataclass(frozen=True, slots=True)
class _ReadBinding:
    prepared: PreparedSdkConnector
    names: frozenset[str]
    http: HttpBinding

    def __call__(self, manifest: SdkManifest) -> TargetCall[HttpTargetInvocation, HttpDispatch]:
        if manifest != self.prepared.manifest:
            return OFFLINE_HTTP(manifest)
        operations = manifest["http_operations"]
        targets = manifest["http_targets"]
        return self.http({
            **manifest,
            "http_operations": {name: operations[name] for name in self.names},
            "http_targets": {key: targets[key] for key in self.http.approved_targets},
        })


def restrict_read_bindings(
    bindings: tuple[TargetBinding, ...], prepared: PreparedSdkConnector, policy: ReadPolicy,
) -> tuple[TargetBinding, ...]:
    if not policy or len(bindings) != 1:
        return (OFFLINE_HTTP,)
    call = bindings[0](prepared.manifest)
    if call.kind is not HTTP or type(call.invocation) is not HttpTargetInvocation:
        return (OFFLINE_HTTP,)
    binding = call.invocation.binding
    manifest = prepared.manifest
    if type(binding) is not HttpBinding or call.invocation.manifest != manifest:
        return (OFFLINE_HTTP,)
    operations = manifest.get("http_operations", {})
    allowed = {
        entry.operation_id: entry.target_id
        for entry in policy
        if entry.source_sha256 == prepared.source_sha256
        and entry.target_id in binding.approved_targets
        and binding.origins.get(entry.target_id) == entry.origin
        and entry.operation_id in operations
        and operations[entry.operation_id]["target"] == entry.target_id
        and operations[entry.operation_id]["method"] == "GET"
    }
    if not allowed:
        return (OFFLINE_HTTP,)
    targets = frozenset(allowed.values())
    http = HttpBinding(targets, _ReadTransport(binding.transport), {key: binding.origins[key] for key in targets})
    return (_ReadBinding(prepared, frozenset(allowed), http),)


def verified_read_bindings(
    bindings: tuple[TargetBinding, ...], prepared: PreparedSdkConnector,
) -> tuple[TargetBinding, ...]:
    if not bindings:
        return ()
    if len(bindings) == 1 and type(binding := bindings[0]) is _ReadBinding and binding.prepared is prepared:
        return bindings
    return (OFFLINE_HTTP,)
