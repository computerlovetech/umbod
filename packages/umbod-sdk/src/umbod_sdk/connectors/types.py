from collections.abc import Mapping
from typing import Any, Literal, NotRequired, TypedDict

from pydantic import ConfigDict, with_config


@with_config(ConfigDict(extra="forbid", strict=True))
class SdkHttpTarget(TypedDict):
    description: str
    authentication: NotRequired[Literal["none", "bearer", "oauth2"]]
    scopes: NotRequired[list[str]]


class ConnectorOptions(TypedDict, total=False):
    http_targets: Mapping[str, str | SdkHttpTarget]
    http_operations: dict[str, dict[str, Any]]
    connection_test: str
