import base64
from hashlib import sha256

import pytest
from pydantic import ValidationError
from umbod_sdk.connectors import UploadedFile

from umbod.core.connectors.uploaded_file import DEFAULT_MAXIMUM_UPLOADED_FILE_BYTES
from umbod.mcp.connectors.file_app import (
    StrictUploadedFilePayloadAdapter,
    UploadedFilePayloadConverter,
    UploadedFileWirePayload,
    upload_evidence,
)


@pytest.mark.parametrize(
    ("media_type", "data"),
    [
        ("application/pdf", b"%PDF-1.7\n"),
        ("image/jpeg", b"\xff\xd8\xff\xe0"),
        ("image/png", b"\x89PNG\r\n\x1a\n"),
        ("image/gif", b"GIF89a"),
        ("image/webp", b"RIFF\x04\x00\x00\x00WEBP"),
    ],
)
def test_converter_creates_immutable_uploaded_file(media_type: str, data: bytes) -> None:
    converter: UploadedFilePayloadConverter = StrictUploadedFilePayloadAdapter(
        DEFAULT_MAXIMUM_UPLOADED_FILE_BYTES
    )
    payload = UploadedFileWirePayload(name="document.bin", type=media_type, size=len(data), data=base64.b64encode(data).decode("ascii"))

    uploaded = converter.convert(payload)

    assert isinstance(uploaded, UploadedFile)
    assert uploaded.read() == data
    assert uploaded.size == len(data)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (
            {"name": "../secret.pdf", "type": "application/pdf", "size": 8, "data": "JVBERi0x"},
            "File name must be a safe basename",
        ),
        (
            {"name": "secret.pdf", "type": "text/plain", "size": 8, "data": "JVBERi0x"},
            "File media type is not supported",
        ),
        (
            {"name": "secret.pdf", "type": "application/pdf", "size": 9, "data": "JVBERi0x"},
            "Declared file size does not match file data",
        ),
        (
            {"name": "secret.pdf", "type": "application/pdf", "size": 6, "data": "bm90cGRm"},
            "File content does not match its declared media type",
        ),
        (
            {"name": "secret.pdf", "type": "application/pdf", "size": 1, "data": "!!!!"},
            "File data is not valid base64",
        ),
    ],
)
def test_converter_rejects_unsafe_or_deceptive_payload(payload: dict[str, object], message: str) -> None:
    converter = StrictUploadedFilePayloadAdapter(DEFAULT_MAXIMUM_UPLOADED_FILE_BYTES)
    wire_payload = UploadedFileWirePayload.model_validate(payload)

    with pytest.raises(ValueError, match=message):
        converter.convert(wire_payload)


def test_converter_rejects_encoded_payload_before_decoding_when_oversized() -> None:
    payload = UploadedFileWirePayload(name="large.pdf", type="application/pdf", size=9, data=base64.b64encode(b"%PDF-1234").decode("ascii"))

    with pytest.raises(ValueError, match="maximum"):
        StrictUploadedFilePayloadAdapter(maximum_bytes=8).convert(payload)


def test_wire_payload_rejects_empty_file() -> None:
    with pytest.raises(ValidationError):
        UploadedFileWirePayload(name="empty.pdf", type="application/pdf", size=0, data="")


def test_evidence_distinguishes_files_with_identical_metadata_without_payloads() -> None:
    converter = StrictUploadedFilePayloadAdapter(maximum_bytes=8)
    contents = (b"%PDF-abc", b"%PDF-xyz")
    files = [
        converter.convert(UploadedFileWirePayload(
            name="same.pdf", type="application/pdf", size=8, data=base64.b64encode(data).decode("ascii"),
        ))
        for data in contents
    ]
    assert [file.read() for file in files] == list(contents)
    assert [upload_evidence(file) for file in files] == [
        {"filename": "same.pdf", "size": 8, "media_type": "application/pdf", "sha256": sha256(data).hexdigest()}
        for data in contents
    ]
