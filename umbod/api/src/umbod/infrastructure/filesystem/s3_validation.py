import ipaddress
import re
from unicodedata import category
from urllib.parse import urlsplit

from pydantic import AfterValidator


def bucket(*, invalid: str, unsupported: str) -> AfterValidator:
    def validate(value: str) -> str:
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", value)
            or any(sequence in value for sequence in ("..", ".-", "-."))
        ):
            raise ValueError(invalid)
        if value.startswith(("xn--", "sthree-", "amzn-s3-demo-")) or value.endswith(
            ("-s3alias", "--ol-s3", ".mrap", "--x-s3", "--table-s3")
        ):
            raise ValueError(unsupported)
        try:
            ipaddress.ip_address(value)
        except ValueError:
            return value
        raise ValueError(invalid)

    return AfterValidator(validate)


def region(error: str) -> AfterValidator:
    def validate(value: str) -> str:
        if not value or any(character.isspace() for character in value):
            raise ValueError(error)
        return value

    return AfterValidator(validate)


def valid_endpoint(value: str) -> bool:
    if not value:
        return True
    parsed = urlsplit(value)
    _ = parsed.port
    return (
        parsed.scheme in ("http", "https")
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
        and not any(character in value for character in "?#\\")
        and not any(character.isspace() or category(character) == "Cc" for character in value)
    )


def prefix(error: str) -> AfterValidator:
    def validate(value: str) -> str:
        if value and (
            "\\" in value
            or any(category(character) == "Cc" for character in value)
            or any(segment in ("", ".", "..") for segment in value.split("/"))
            or len(value.encode("utf-8")) > 991
        ):
            raise ValueError(error)
        return value

    return AfterValidator(validate)
