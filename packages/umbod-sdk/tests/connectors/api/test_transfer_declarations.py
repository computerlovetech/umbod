from typing import Any

import pytest

from umbod_sdk.connectors.api.http_binary import validate_media_type
from umbod_sdk.connectors.api.http_operations import validate_http_operations


PDF = "application/pdf"
BINARY = {"request_encoding": "binary", "request_media_type": PDF}
MULTIPART = {"request_encoding": "multipart", "file_fields": {"file": PDF}}


def _schema(name: str, kind: str = "string") -> dict[str, Any]:
    return {"type": "object", "properties": {name: {"type": kind}}, "additionalProperties": False}


def _validate(options: dict[str, Any]) -> None:
    operation = {"method": "POST", "target": "api", "path": ["files"], **options}
    validate_http_operations({"transfer": operation}, {"api": "File service"})


@pytest.mark.parametrize("value", [
    "application/octet-stream", "0/9", "a!#$&^_.+-/b!#$&^_.+-", "a" * 63 + "/" + "b" * 63,
])
def test_literal_media_type_is_preserved(value: str) -> None:
    assert validate_media_type(value) == value


@pytest.mark.parametrize("value", [
    None, [], 1, "", "application", "/pdf", "application/", "application/pdf/extra", "application/*",
    "*/pdf", "multipart/mixed", "application/PDF", "Application/pdf", "application/pdf;version=1",
    "text/plain\n", "text/plain\r\nX: y", " text/plain", "text/plain ", "text/é", "_a/b", "a/+b",
    "a" * 64 + "/b", "a/" + "b" * 64,
])
def test_nonliteral_media_types_are_rejected(value: object) -> None:
    with pytest.raises(ValueError, match="media type"):
        validate_media_type(value)


@pytest.mark.parametrize("options", [
    {"request_encoding": "binary"}, {"request_media_type": PDF}, {"file_fields": {"file": PDF}},
    BINARY | {"method": "GET"}, BINARY | {"method": "HEAD"}, BINARY | {"method": "DELETE"},
    BINARY | {"request_schema": _schema("name")}, BINARY | {"file_fields": {"file": PDF}},
    BINARY | {"request_media_type": "application/*"}, BINARY | {"request_media_type": None},
    {"request_encoding": "form", "request_schema": _schema("tag"), "file_fields": {"file": PDF}},
    {"request_encoding": "json", "request_schema": _schema("tag"), "request_media_type": PDF},
    {"request_encoding": "multipart"}, MULTIPART | {"method": "DELETE"}, MULTIPART | {"boundary": "chosen"},
    MULTIPART | {"request_media_type": PDF}, MULTIPART | {"file_fields": {}}, MULTIPART | {"file_fields": []},
    MULTIPART | {"file_fields": {"file": [PDF]}}, MULTIPART | {"file_fields": {"file": "multipart/mixed"}},
    MULTIPART | {"file_fields": {f"file{i}": PDF for i in range(17)}},
    MULTIPART | {"request_schema": _schema("file")}, MULTIPART | {"request_schema": _schema("count", "integer")},
    MULTIPART | {"request_schema": _schema("tag") | {"additionalProperties": True}},
    MULTIPART | {"request_schema": _schema("tag") | {"description": "x" * 16384}},
    {"response_media_type": PDF, "method": "HEAD"}, {"response_media_type": PDF, "response_schema": _schema("code")},
    {"response_media_type": "application/pdf; version=1"}, {"response_media_type": None},
])
def test_invalid_transfer_contract_fails_before_invocation(options: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="transfer"):
        _validate(options)


@pytest.mark.parametrize("name", ["", ".hidden", "-field", "[file]", "a b", "a/b", 'a"b', "a\r\nX: y", "a\n", "é", "a" * 129])
def test_unsafe_part_names_are_rejected_for_text_and_files(name: str) -> None:
    with pytest.raises(ValueError, match="transfer"):
        _validate(MULTIPART | {"file_fields": {name: PDF}})
    with pytest.raises(ValueError, match="transfer"):
        _validate(MULTIPART | {"request_schema": _schema(name)})


def test_sixteen_files_and_maximum_length_field_names_are_valid() -> None:
    files = {f"file{i}": PDF for i in range(15)}
    files["_" + "a" * 127] = PDF
    _validate(MULTIPART | {"file_fields": files, "request_schema": _schema("0tags[0].a-b")})
