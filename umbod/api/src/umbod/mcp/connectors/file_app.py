import base64
import binascii
from hashlib import sha256
from typing import Protocol

from pydantic import ConfigDict, Field, JsonValue
from umbod_sdk.connectors.uploaded_file import UploadedFile

from umbod.core.connectors.uploaded_file import UploadMetadata
from umbod.proxies import Model


class UploadedFileWirePayload(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=255)
    type: str
    size: int = Field(gt=0)
    data: str = Field(min_length=1, repr=False)


class UploadedFilePayloadConverter(Protocol):
    def convert(self, payload: UploadedFileWirePayload) -> UploadedFile: ...


class StrictUploadedFilePayloadAdapter:
    def __init__(self, maximum_bytes: int) -> None:
        if type(maximum_bytes) is not int or maximum_bytes <= 0:
            raise ValueError("maximum uploaded file size must be positive")
        self._maximum_bytes = maximum_bytes

    def convert(self, payload: UploadedFileWirePayload) -> UploadedFile:
        metadata = UploadMetadata(payload.name, payload.type, payload.size)
        self._check_encoded_size(payload.data)
        try:
            data = base64.b64decode(payload.data, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ValueError("File data is not valid base64") from error
        if base64.b64encode(data).decode("ascii") != payload.data:
            raise ValueError("File data is not valid base64")
        return metadata.decode(data, self._maximum_bytes)

    def _check_encoded_size(self, encoded: str) -> None:
        encoded_length = len(encoded)
        if encoded_length % 4 != 0:
            raise ValueError("File data is not valid base64")
        padding = len(encoded) - len(encoded.rstrip("="))
        if padding > 2:
            raise ValueError("File data is not valid base64")
        decoded_length = encoded_length // 4 * 3 - padding
        if decoded_length > self._maximum_bytes:
            raise ValueError("File exceeds the maximum allowed size")


def upload_evidence(file: UploadedFile) -> dict[str, JsonValue]:
    return {
        "filename": file.filename,
        "media_type": file.media_type,
        "size": file.size,
        "sha256": sha256(file.read()).hexdigest(),
    }
