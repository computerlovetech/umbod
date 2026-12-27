from dataclasses import dataclass, field
from enum import Enum

from .contracts import PreparedSdkConnector
from .targets import HTTP, HttpBinding, TargetRegistry


class ConnectionTestResult(Enum):
    SUCCESS = "success"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ConnectionTestAuthorization:
    source_sha256: str
    manifest_sha256: str
    operation: str
    target: str
    binding: HttpBinding = field(repr=False)

    def approves(self, connector: PreparedSdkConnector, operation: str, target: str) -> bool:
        pins = (self.source_sha256, self.manifest_sha256, self.operation, self.target)
        return (
            all(type(pin) is str for pin in pins)
            and pins == (connector.source_sha256, connector.manifest_sha256, operation, target)
            and type(self.binding) is HttpBinding
            and type(self.binding.approved_targets) is frozenset
            and target in self.binding.approved_targets
            and target in self.binding.origins
        )


async def probe_connection(
    connector: PreparedSdkConnector, authorization: ConnectionTestAuthorization, targets: TargetRegistry,
) -> ConnectionTestResult:
    manifest = connector.manifest
    if type(authorization) is not ConnectionTestAuthorization or "connection_test" not in manifest:
        return ConnectionTestResult.FAILED
    operation = manifest["connection_test"]
    declaration = manifest["http_operations"][operation]
    target = declaration["target"]
    if not authorization.approves(connector, operation, target):
        return ConnectionTestResult.FAILED
    manifest["http_operations"] = {operation: declaration}
    manifest["http_targets"] = {target: manifest["http_targets"][target]}
    binding = HttpBinding(frozenset({target}), authorization.binding.transport, {target: authorization.binding.origins[target]})
    async with targets.open(HTTP, binding(manifest).invocation) as dispatch:
        response = await dispatch({"operation": operation, "path": {}, "query": {}})
    status = response.get("status")
    if type(status) is int and 200 <= status < 300:
        return ConnectionTestResult.SUCCESS
    return ConnectionTestResult.FAILED
