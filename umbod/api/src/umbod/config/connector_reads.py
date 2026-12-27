import json
from typing import Annotated

from pydantic import BeforeValidator
from pydantic_settings import NoDecode

from umbod.core.connectors.sdk.targets.read_policy import ReadPolicy


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate connector read field")
    return fields


def _decode_policy(value: object) -> object:
    if isinstance(value, str):
        value = json.loads(value, object_pairs_hook=_unique_fields)
    if not isinstance(value, (list, frozenset)):
        raise ValueError("Expected a connector read operations array")
    return value


ConnectorReadOperations = Annotated[ReadPolicy, NoDecode, BeforeValidator(_decode_policy)]
