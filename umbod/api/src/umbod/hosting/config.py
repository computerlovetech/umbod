import ipaddress
import re
from typing import Literal
from unicodedata import category
from urllib.parse import urlsplit

from pydantic import field_validator

from umbod.config import defaults
from umbod.config.base import ConfigModel


type DeploymentMode = Literal["standalone", "cluster"]
OIDC_AUTH_RECIPES = ("auth0", "entra", "google")


class RuntimeConfig(ConfigModel):
    deployment_mode: DeploymentMode = "standalone"
    app_name: str = defaults.APP_NAME
    log_level: str = defaults.LOG_LEVEL
    access_log_enabled: bool = defaults.ACCESS_LOG_ENABLED
    profile: str = "local"
    auth: str = "simulation"


def validate_collector_base_url(value: str) -> str:
    if any(category(character) == "Cc" for character in value):
        raise ValueError("Public collector base URL must not contain controls")
    if not value.strip():
        return ""
    if any(character.isspace() for character in value) or "\\" in value:
        raise ValueError("Public collector base URL must not contain whitespace or controls")
    parsed = urlsplit(value)
    port = parsed.port
    hostname = parsed.hostname
    if (
        parsed.scheme not in ("https", "http")
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or "?" in value
        or "#" in value
        or not re.fullmatch(r"(?:\[[0-9A-Fa-f:.]+\]|[^:\[\]]+)(?::[0-9]+)?", parsed.netloc)
        or (port is not None and port == 0)
    ):
        raise ValueError("Public collector base URL must be absolute HTTP(S) without credentials, query, or fragment")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        labels = hostname.encode("idna").decode("ascii").rstrip(".").split(".")
        if len(hostname) > 253 or any(
            not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in labels
        ):
            raise ValueError("Public collector base URL has an invalid host") from None
        loopback = hostname.lower() == "localhost"
    else:
        if "%" in hostname:
            raise ValueError("Public collector base URL has an invalid host")
        loopback = address.is_loopback
    if parsed.scheme == "http" and not loopback:
        raise ValueError("Public collector base URL requires HTTPS outside loopback")
    return value.rstrip("/")


def validate_site_origin(value: str) -> str:
    try:
        origin = validate_collector_base_url(value)
        if not origin or urlsplit(value).path not in ("", "/"):
            raise ValueError("Invalid origin")
    except ValueError:
        raise ValueError(
            "Public site origin must be an absolute HTTPS origin without credentials, path, query, fragment, whitespace, controls, or backslashes; HTTP requires loopback"
        ) from None
    return origin


class EndpointsConfig(ConfigModel):
    site_base_url: str = defaults.PUBLIC_SITE_ORIGIN
    api_base_url: str = defaults.PUBLIC_API_ORIGIN
    private_api_base_url: str = defaults.INTERNAL_API_ORIGIN
    mcp_base_url: str = defaults.PUBLIC_MCP_ORIGIN
    collector_base_url: str = ""

    @field_validator("site_base_url")
    @classmethod
    def validate_public_site_origin(cls, value: str) -> str:
        return validate_site_origin(value)

    @field_validator("collector_base_url")
    @classmethod
    def validate_collector_url(cls, value: str) -> str:
        return validate_collector_base_url(value)

    @field_validator("api_base_url")
    @classmethod
    def validate_public_api_origin(cls, value: str) -> str:
        parsed = urlsplit(value)
        loopback = parsed.hostname in ("localhost", "127.0.0.1", "::1")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
            raise ValueError("public API origin must use HTTPS")
        if (
            parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "public API origin must not contain credentials, query, or fragment"
            )
        if parsed.path not in ("", "/"):
            raise ValueError("public API origin must not contain a path")
        return value.rstrip("/")
