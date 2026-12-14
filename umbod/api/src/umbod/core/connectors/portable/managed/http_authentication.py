import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import AfterValidator, ConfigDict, Field, SecretStr

from umbod_sdk.connectors.api.http_headers import validate_token_slot

from umbod.core.connectors.http_authorization import is_bearer_token68
from umbod.proxies import Model

from .models import ManagedHttpTargetDeclaration
from .pinned_source import EffectivePortablePin

_ORIGIN = re.compile(r"https://([a-z0-9.-]{1,253})/?", re.ASCII | re.IGNORECASE)
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NUMERIC_SUFFIX = re.compile(r"(?:[0-9]+|0x[0-9a-f]*)")


def canonical_http_origin(value: str) -> str:
    matched = _ORIGIN.fullmatch(value)
    if matched is None:
        raise ValueError("Invalid portable HTTP origin")
    hostname = matched[1].lower()
    labels = hostname.split(".")
    if len(labels) < 2 or _NUMERIC_SUFFIX.fullmatch(labels[-1]):
        raise ValueError("Invalid portable HTTP origin")
    if not all(_DNS_LABEL.fullmatch(label) for label in labels):
        raise ValueError("Invalid portable HTTP origin")
    return f"https://{hostname}"


PortableHttpOrigin = Annotated[str, AfterValidator(canonical_http_origin)]
MAX_PORTABLE_TOKEN_LENGTH = 4096
MAX_PORTABLE_TOKEN_SLOTS = 16


def validate_bearer_token(value: SecretStr) -> SecretStr:
    token = value.get_secret_value()
    if len(token) > MAX_PORTABLE_TOKEN_LENGTH or not is_bearer_token68(token):
        raise ValueError("Invalid portable HTTP bearer token")
    return value


PortableBearerToken = Annotated[
    SecretStr, AfterValidator(validate_bearer_token), Field(json_schema_extra={"maxLength": MAX_PORTABLE_TOKEN_LENGTH}),
]


def validate_header_token(value: SecretStr) -> SecretStr:
    token = value.get_secret_value()
    if not 1 <= len(token) <= MAX_PORTABLE_TOKEN_LENGTH or not re.fullmatch(r"[!-~]+", token):
        raise ValueError("Invalid portable HTTP header token")
    return value


PortableHeaderToken = Annotated[
    SecretStr, AfterValidator(validate_header_token),
    Field(json_schema_extra={"minLength": 1, "maxLength": MAX_PORTABLE_TOKEN_LENGTH, "pattern": "^[!-~]+$"}),
]
PortableHttpAuthenticationType = Literal["none", "bearer", "header_token"]


def _validated_slot(slot: str) -> str:
    validate_token_slot(slot)
    return slot


def accepts_authentication(token_headers: dict[str, str], authentication_type: PortableHttpAuthenticationType) -> bool:
    return bool(token_headers) == (authentication_type == "header_token")


class PortableHttpAuthenticationMetadata(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    origin: PortableHttpOrigin
    authentication_type: PortableHttpAuthenticationType


class UnauthenticatedPortableHttp(PortableHttpAuthenticationMetadata):
    authentication_type: Literal["none"]


class BearerPortableHttp(PortableHttpAuthenticationMetadata):
    authentication_type: Literal["bearer"]
    bearer_token: PortableBearerToken


class HeaderTokenPortableHttp(PortableHttpAuthenticationMetadata):
    authentication_type: Literal["header_token"]
    header_tokens: dict[Annotated[str, AfterValidator(_validated_slot)], PortableHeaderToken] = Field(
        min_length=1, max_length=MAX_PORTABLE_TOKEN_SLOTS, repr=False,
    )


type PortableHttpAuthentication = UnauthenticatedPortableHttp | BearerPortableHttp | HeaderTokenPortableHttp


def accepts_credentials(token_headers: dict[str, str], authentication: PortableHttpAuthentication) -> bool:
    if isinstance(authentication, HeaderTokenPortableHttp):
        return bool(token_headers) and authentication.header_tokens.keys() == token_headers.keys()
    return not token_headers


class PortableHttpAuthenticationErrorCode(StrEnum):
    STALE = "portable_http_authentication_revision_stale"
    TARGET_UNDECLARED = "portable_http_target_undeclared"
    TYPE_MISMATCH = "portable_http_authentication_type_mismatch"
    SECRET_UNAVAILABLE = "portable_http_authentication_secret_unavailable"
    WRITE_UNCONFIRMED = "portable_http_authentication_write_unconfirmed"


class PortableHttpAuthenticationError(Exception):
    def __init__(self, code: PortableHttpAuthenticationErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


class PortableHttpAuthorizationUnavailable(Exception):
    pass


@dataclass(frozen=True, slots=True)
class VersionedPortableHttpAuthentication:
    authentication: PortableHttpAuthenticationMetadata
    version: UUID
    available: bool


@dataclass(frozen=True, slots=True)
class PortableHttpAuthenticationSnapshot:
    pin: EffectivePortablePin
    targets: tuple[ManagedHttpTargetDeclaration, ...]
    configured: Mapping[str, VersionedPortableHttpAuthentication]

    @property
    def active_revision_id(self) -> UUID:
        return self.pin.revision.revision_id

    @property
    def ready(self) -> bool:
        return self.configured.keys() == {target.target_id for target in self.targets} and all(
            entry.available for entry in self.configured.values()
        )


@dataclass(frozen=True, slots=True)
class PortableHttpAuthenticationKey:
    connector_id: UUID
    expected_active_revision_id: UUID
    target_id: str


class PortableHttpAuthenticationStore(Protocol):
    async def read(self, connector_id: UUID) -> PortableHttpAuthenticationSnapshot: ...
    async def put(self, key: PortableHttpAuthenticationKey, authentication: PortableHttpAuthentication) -> None: ...
    async def delete(self, key: PortableHttpAuthenticationKey) -> None: ...
