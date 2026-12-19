from typing import Literal, NotRequired, TypedDict

from pydantic import ConfigDict, with_config

from umbod_sdk.connectors.api.http_operations import validate_http_operations
from umbod_sdk.connectors.api.targets import TargetDeclarations, TargetKindId
from umbod_sdk.connectors.declaration import http_authoring


@with_config(ConfigDict(extra="forbid", strict=True))
class PortableHttpTarget(TypedDict):
    description: str
    authentication: NotRequired[Literal["none", "bearer", "oauth2"]]
    scopes: NotRequired[list[str]]


def _http_declarations() -> TargetDeclarations[str | PortableHttpTarget]:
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
