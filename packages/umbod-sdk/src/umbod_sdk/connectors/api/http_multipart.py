import re
import secrets
from typing import Any

from jsonschema import Draft202012Validator

from umbod_sdk.connectors.api.http_binary import MAX_BODY_BYTES, decode_binary, validate_media_type
from umbod_sdk.connectors.api.http_errors import HttpBoundaryError

_FIELD = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\[\]-]{0,127}")
_FILENAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,127}")
_MAX_PARTS = 64
_BOUNDARY_BYTES = 24
_DELIMITER_SIZE = 2 + 2 * _BOUNDARY_BYTES + 2


def validate_file_fields(files: object, properties: dict[str, Any]) -> None:
    if type(files) is not dict or not 1 <= len(files) <= 16 or files.keys() & properties.keys():
        raise ValueError("Expected 1 to 16 distinct multipart file fields")
    for name in (*files, *properties):
        if type(name) is not str or not _FIELD.fullmatch(name):
            raise ValueError("Invalid multipart field name")
    for media_type in files.values():
        validate_media_type(media_type)


class _Multipart:
    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self._remaining = MAX_BODY_BYTES - (_DELIMITER_SIZE + 2)

    def _reserve(self, size: int) -> None:
        if size > self._remaining:
            raise HttpBoundaryError("limit_exceeded")
        self._remaining -= size

    def add_fields(self, fields: dict[str, Any], file_count: int) -> None:
        for name, value in fields.items():
            items = value if type(value) is list else [value]
            if not items:
                raise HttpBoundaryError("invalid_request")
            if len(self._parts) + len(items) + file_count > _MAX_PARTS:
                raise HttpBoundaryError("limit_exceeded")
            header = f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("ascii")
            for item in items:
                if type(item) is not str:
                    raise HttpBoundaryError("invalid_request")
                self._reserve(_DELIMITER_SIZE + len(header) + len(item) + 2)
                try:
                    data = item.encode("utf-8")
                except UnicodeError:
                    raise HttpBoundaryError("invalid_request") from None
                self._reserve(len(data) - len(item))
                self._parts.append(header + data + b"\r\n")

    def add_file(self, name: str, media_type: str, file: object) -> None:
        if type(file) is not dict or file.keys() != {"filename", "base64"}:
            raise HttpBoundaryError("invalid_request")
        filename = file["filename"]
        if type(filename) is not str or not _FILENAME.fullmatch(filename):
            raise HttpBoundaryError("invalid_request")
        header = (
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: {media_type}\r\n\r\n"
        ).encode("ascii")
        self._reserve(_DELIMITER_SIZE + len(header) + 2)
        data = decode_binary(file["base64"], self._remaining)
        self._reserve(len(data))
        self._parts.append(header + data + b"\r\n")

    def finish(self) -> tuple[bytes, str]:
        for _ in range(8):
            boundary = secrets.token_hex(_BOUNDARY_BYTES)
            token = boundary.encode("ascii")
            if not any(token in part for part in self._parts):
                delimiter = b"--" + token + b"\r\n"
                return delimiter + delimiter.join(self._parts) + b"--" + token + b"--\r\n", boundary
        raise HttpBoundaryError("invalid_request")


def encode_multipart(
    payload: object, file_fields: dict[str, str], schema: dict[str, Any]
) -> tuple[bytes, str]:
    if type(payload) is not dict or payload.keys() != {"fields", "files"}:
        raise HttpBoundaryError("invalid_request")
    fields, files = payload["fields"], payload["files"]
    if type(files) is not dict or files.keys() != file_fields.keys():
        raise HttpBoundaryError("invalid_request")
    if type(fields) is not dict or any(type(name) is not str for name in files):
        raise HttpBoundaryError("invalid_request")
    if len(fields) + len(files) > _MAX_PARTS:
        raise HttpBoundaryError("limit_exceeded")
    properties = schema.get("properties", {})
    if any(type(name) is not str or name not in properties for name in fields):
        raise HttpBoundaryError("invalid_request")
    body = _Multipart()
    body.add_fields(fields, len(files))
    if schema and not Draft202012Validator(schema).is_valid(fields):
        raise HttpBoundaryError("request_contract_mismatch")
    for name, media_type in file_fields.items():
        body.add_file(name, media_type, files[name])
    return body.finish()
