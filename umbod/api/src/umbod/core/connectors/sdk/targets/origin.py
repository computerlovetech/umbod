import re

_ORIGIN = re.compile(r"https://([a-z0-9.-]{1,253})/?", re.ASCII | re.IGNORECASE)
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NUMERIC_SUFFIX = re.compile(r"(?:[0-9]+|0x[0-9a-f]*)")


def canonical_http_origin(value: str) -> str:
    matched = _ORIGIN.fullmatch(value)
    if matched is None:
        raise ValueError("Invalid SDK HTTP origin")
    hostname = matched[1].lower()
    labels = hostname.split(".")
    if len(labels) < 2 or _NUMERIC_SUFFIX.fullmatch(labels[-1]):
        raise ValueError("Invalid SDK HTTP origin")
    if not all(_DNS_LABEL.fullmatch(label) for label in labels):
        raise ValueError("Invalid SDK HTTP origin")
    return f"https://{hostname}"
