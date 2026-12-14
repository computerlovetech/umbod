import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import AfterValidator, ConfigDict, Field, SecretStr

from umbod_sdk.connectors.api.http_headers import validate_token_slot
from umbod_sdk.connectors.declaration import normalize_oauth_scopes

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
PortableHttpAuthenticationType = Literal["none", "bearer", "header_token", "oauth2"]


def canonical_token_endpoint(value: str) -> str:
    matched = re.fullmatch(r"(https://[a-z0-9.-]+)(/[a-z0-9._~/-]*)", value, re.ASCII | re.IGNORECASE)
    if matched is None:
        raise ValueError("Invalid OAuth2 token endpoint")
    origin = canonical_http_origin(matched[1])
    path = matched[2]
    if origin.endswith((".localhost", ".local", ".internal", ".home.arpa")):
        raise ValueError("Invalid OAuth2 token endpoint")
    if "//" in path or any(segment in {".", ".."} for segment in path.split("/")):
        raise ValueError("Invalid OAuth2 token endpoint")
    return origin + path


PortableTokenEndpoint = Annotated[str, Field(max_length=2048), AfterValidator(canonical_token_endpoint)]
PortableOAuth2Scopes = Annotated[list[str], Field(max_length=32), AfterValidator(normalize_oauth_scopes)]


def _validated_slot(slot: str) -> str:
    validate_token_slot(slot)
    return slot


def accepts_authentication(target: ManagedHttpTargetDeclaration, authentication_type: PortableHttpAuthenticationType) -> bool:
    if target.token_headers:
        return authentication_type == "header_token"
    return authentication_type in {
        "unspecified": {"none", "bearer", "oauth2"},
        "none": {"none"},
        "bearer": {"bearer", "oauth2"},
        "oauth2": {"oauth2"},
    }[target.authentication]


class _PortableHttpBinding(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    origin: PortableHttpOrigin
    authentication_type: PortableHttpAuthenticationType


class PortableHttpAuthenticationMetadata(_PortableHttpBinding):
    token_endpoint: PortableTokenEndpoint | None = None
    scopes: PortableOAuth2Scopes = Field(default_factory=list)


class UnauthenticatedPortableHttp(_PortableHttpBinding):
    authentication_type: Literal["none"]


class BearerPortableHttp(_PortableHttpBinding):
    authentication_type: Literal["bearer"]
    bearer_token: PortableBearerToken


class OAuth2PortableHttp(_PortableHttpBinding):
    authentication_type: Literal["oauth2"]
    token_endpoint: PortableTokenEndpoint
    client_id: str = Field(min_length=1, max_length=256, pattern=r"^[!-9;-~]+$", repr=False)
    client_secret: PortableHeaderToken = Field(repr=False)
    scopes: PortableOAuth2Scopes


class HeaderTokenPortableHttp(_PortableHttpBinding):
    authentication_type: Literal["header_token"]
    header_tokens: dict[Annotated[str, AfterValidator(_validated_slot)], PortableHeaderToken] = Field(
        min_length=1, max_length=MAX_PORTABLE_TOKEN_SLOTS, repr=False,
    )


type PortableHttpAuthentication = UnauthenticatedPortableHttp | BearerPortableHttp | HeaderTokenPortableHttp | OAuth2PortableHttp


def authentication_metadata(authentication: PortableHttpAuthentication) -> PortableHttpAuthenticationMetadata:
    return PortableHttpAuthenticationMetadata.model_validate(authentication, from_attributes=True)


def accepts_metadata(target: ManagedHttpTargetDeclaration, metadata: PortableHttpAuthenticationMetadata) -> bool:
    if not accepts_authentication(target, metadata.authentication_type):
        return False
    if metadata.authentication_type == "oauth2":
        return metadata.token_endpoint is not None and set(target.scopes).issubset(metadata.scopes)
    return not target.scopes and metadata.token_endpoint is None and not metadata.scopes


def accepts_credentials(target: ManagedHttpTargetDeclaration, authentication: PortableHttpAuthentication) -> bool:
    if not accepts_metadata(target, authentication_metadata(authentication)):
        return False
    if isinstance(authentication, HeaderTokenPortableHttp):
        return authentication.header_tokens.keys() == target.token_headers.keys()
    return True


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
