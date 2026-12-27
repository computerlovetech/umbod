import re
from dataclasses import dataclass
from pathlib import PurePath

from umbod_sdk.connectors.uploaded_file import UploadedFile, create_uploaded_file


ALLOWED_FILE_MEDIA_TYPES = frozenset(
    {"application/pdf", "image/jpeg", "image/png", "image/gif", "image/webp"}
)
DEFAULT_MAXIMUM_UPLOADED_FILE_BYTES = 10 * 1024 * 1024
_SAFE_FILENAME_PATTERN = re.compile(r"^[^\x00-\x1f\x7f]+$")


@dataclass(frozen=True, slots=True)
class UploadMetadata:
    filename: str
    media_type: str
    size: int

    def __post_init__(self) -> None:
        supplied_name = self.filename
        if type(supplied_name) is not str:
            raise ValueError("File name must be a safe basename")
        normalized = supplied_name.replace("\\", "/")
        filename = PurePath(normalized).name
        if filename != supplied_name or filename in {".", ".."}:
            raise ValueError("File name must be a safe basename")
        if len(filename) > 255 or not _SAFE_FILENAME_PATTERN.fullmatch(filename):
            raise ValueError("File name must be a safe basename of at most 255 characters")
        if type(self.media_type) is not str or self.media_type not in ALLOWED_FILE_MEDIA_TYPES:
            raise ValueError("File media type is not supported")
        if type(self.size) is not int or self.size <= 0:
            raise ValueError("File size must be a positive integer")

    def decode(self, data: bytes, maximum_bytes: int) -> UploadedFile:
        if type(data) is not bytes:
            raise ValueError("File data must be bytes")
        if not data:
            raise ValueError("Empty files are not supported")
        if len(data) > maximum_bytes:
            raise ValueError("File exceeds the maximum allowed size")
        if len(data) != self.size:
            raise ValueError("Declared file size does not match file data")
        if not _matches_signature(self.media_type, data):
            raise ValueError("File content does not match its declared media type")
        return create_uploaded_file(self.filename, self.media_type, data)


def _matches_signature(media_type: str, data: bytes) -> bool:
    if media_type == "application/pdf":
        return data.startswith(b"%PDF-")
    if media_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if media_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if media_type == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if media_type == "image/webp":
        return len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    return False
