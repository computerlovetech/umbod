import json
import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from umbod_sdk.connector_sources.assets import validate_file_names

DESCRIPTOR = "umbod-sources.json"
METADATA_LIMIT = 64 * 1024


def validate_directory(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", value) or re.fullmatch(
        r"con|prn|aux|nul|(?:com|lpt)[1-9]", value.lower()
    ):
        raise ValueError("Invalid connector directory")
    return value


type ConnectorDirectory = Annotated[str, AfterValidator(validate_directory)]


class SourceDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    directory: ConnectorDirectory
    files: list[str] = Field(min_length=1, max_length=16)


class _Descriptor(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: int
    connectors: list[SourceDeclaration] = Field(min_length=1, max_length=16)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate descriptor key")
    return result


def parse_descriptor(raw: bytes) -> tuple[SourceDeclaration, ...]:
    if len(raw) > METADATA_LIMIT:
        raise ValueError("Oversized source descriptor")
    try:
        data = json.loads(raw.decode(), object_pairs_hook=_unique_keys)
        descriptor = _Descriptor.model_validate(data)
    except (ValueError, RecursionError):
        raise ValueError("Invalid umbod-sources.json; declare 1–16 source directories") from None
    if descriptor.version != 1:
        raise ValueError("Unsupported source descriptor version")
    directories = {item.directory.lower() for item in descriptor.connectors}
    if len(directories) != len(descriptor.connectors):
        raise ValueError("Duplicate connector directory")
    for item in descriptor.connectors:
        validate_file_names(item.files)
    return tuple(descriptor.connectors)
