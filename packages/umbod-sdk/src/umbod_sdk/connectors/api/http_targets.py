from umbod_sdk.connectors.api.http_operations import validate_http_operations
from umbod_sdk.connectors.api.targets import TargetDeclarations, TargetKindId
from umbod_sdk.connectors.declaration import http_authoring
from umbod_sdk.connectors.types import SdkHttpTarget as SdkHttpTarget


def _http_declarations() -> TargetDeclarations[str | SdkHttpTarget]:
    authoring = http_authoring()
    return TargetDeclarations(
        kind=TargetKindId(authoring.kind),
        targets_field=authoring.targets_field,
        operations_field=authoring.operations_field,
        required=authoring.required,
        normalize=authoring.normalize,
        validate_operations=validate_http_operations,
    )


HTTP_DECLARATIONS = _http_declarations()
