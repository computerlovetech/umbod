import base64
import re

from umbod_sdk.connectors.api.http_errors import HttpBoundaryError

MAX_BODY_BYTES = 1024 * 1024
_COMPONENT = r"[a-z0-9][a-z0-9!#$&^_.+-]{0,62}"
_MEDIA_TYPE = re.compile(rf"{_COMPONENT}/{_COMPONENT}")
_TOKEN = r"[!#$%&'*+.^_\x60|~0-9A-Za-z-]++"
_QUOTED = r'"(?:[\t !#-\[\]-~\x80-\xff]|\\[\t -~\x80-\xff])*+"'
_PARAMETERS = re.compile(rf"(?:[ \t]*+;[ \t]*+{_TOKEN}=(?:{_TOKEN}|{_QUOTED}))*+")


def validate_media_type(value: object) -> str:
    if type(value) is not str or not _MEDIA_TYPE.fullmatch(value) or value.startswith("multipart/"):
        raise ValueError("Invalid binary media type")
    return value


def matches_content_type(value: object, expected: str) -> bool:
    if type(value) is not str:
        return False
    media_type, separator, parameters = value.strip(" \t").partition(";")
    media_type = media_type.rstrip(" \t")
    return (
        media_type.isascii()
        and media_type.lower() == expected
        and _PARAMETERS.fullmatch(separator + parameters) is not None
    )


def decode_binary(value: object, budget: int) -> bytes:
    if type(value) is not str:
        raise HttpBoundaryError("invalid_request")
    if len(value) > 4 * ((budget + 2) // 3):
        raise HttpBoundaryError("limit_exceeded")
    try:
        body = base64.b64decode(value, validate=True)
    except ValueError:
        raise HttpBoundaryError("invalid_request") from None
    if len(body) > budget:
        raise HttpBoundaryError("limit_exceeded")
    if base64.b64encode(body).decode("ascii") != value:
        raise HttpBoundaryError("invalid_request")
    return body
