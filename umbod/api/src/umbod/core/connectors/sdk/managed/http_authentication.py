import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, ConfigDict, Field, SecretStr

from umbod_sdk.connectors.api.http_headers import validate_token_slot
from umbod_sdk.connectors.declaration import normalize_oauth_scopes

from umbod.core.connectors.http_authorization import is_bearer_token68
from umbod.proxies import Model

from ..targets.origin import canonical_http_origin
from .http_inventory import ManagedHttpTargetDeclaration
from .pinned_source import EffectiveSdkPin
from .target_readiness import bindings_ready

SdkHttpOrigin = Annotated[str, AfterValidator(canonical_http_origin)]
MAX_SDK_TOKEN_LENGTH = 4096
MAX_SDK_TOKEN_SLOTS = 16


def validate_bearer_token(value: SecretStr) -> SecretStr:
    token = value.get_secret_value()
    if len(token) > MAX_SDK_TOKEN_LENGTH or not is_bearer_token68(token):
        raise ValueError("Invalid SDK HTTP bearer token")
    return value


SdkBearerToken = Annotated[
    SecretStr, AfterValidator(validate_bearer_token), Field(json_schema_extra={"maxLength": MAX_SDK_TOKEN_LENGTH}),
]


def validate_header_token(value: SecretStr) -> SecretStr:
    token = value.get_secret_value()
    if not 1 <= len(token) <= MAX_SDK_TOKEN_LENGTH or not re.fullmatch(r"[!-~]+", token):
        raise ValueError("Invalid SDK HTTP header token")
    return value


SdkHeaderToken = Annotated[
    SecretStr, AfterValidator(validate_header_token),
    Field(json_schema_extra={"minLength": 1, "maxLength": MAX_SDK_TOKEN_LENGTH, "pattern": "^[!-~]+$"}),
]
SdkHttpAuthenticationType = Literal["none", "bearer", "header_token", "oauth2"]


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


SdkTokenEndpoint = Annotated[str, Field(max_length=2048), AfterValidator(canonical_token_endpoint)]
SdkOAuth2Scopes = Annotated[list[str], Field(max_length=32), AfterValidator(normalize_oauth_scopes)]


def _validated_slot(slot: str) -> str:
    validate_token_slot(slot)
    return slot


def accepts_authentication(target: ManagedHttpTargetDeclaration, authentication_type: SdkHttpAuthenticationType) -> bool:
    if target.token_headers:
        return authentication_type == "header_token"
    return authentication_type in {
        "unspecified": {"none", "bearer", "oauth2"},
        "none": {"none"},
        "bearer": {"bearer", "oauth2"},
        "oauth2": {"oauth2"},
    }[target.authentication]


class _SdkHttpBinding(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    origin: SdkHttpOrigin
    authentication_type: SdkHttpAuthenticationType


class SdkHttpAuthenticationMetadata(_SdkHttpBinding):
    token_endpoint: SdkTokenEndpoint | None = None
    scopes: SdkOAuth2Scopes = Field(default_factory=list)


class UnauthenticatedSdkHttp(_SdkHttpBinding):
    authentication_type: Literal["none"]


class BearerSdkHttp(_SdkHttpBinding):
    authentication_type: Literal["bearer"]
    bearer_token: SdkBearerToken


class OAuth2SdkHttp(_SdkHttpBinding):
    authentication_type: Literal["oauth2"]
    token_endpoint: SdkTokenEndpoint
    client_id: str = Field(min_length=1, max_length=256, pattern=r"^[!-9;-~]+$", repr=False)
    client_secret: SdkHeaderToken = Field(repr=False)
    scopes: SdkOAuth2Scopes


class HeaderTokenSdkHttp(_SdkHttpBinding):
    authentication_type: Literal["header_token"]
    header_tokens: dict[Annotated[str, AfterValidator(_validated_slot)], SdkHeaderToken] = Field(
        min_length=1, max_length=MAX_SDK_TOKEN_SLOTS, repr=False,
    )


type SdkHttpAuthentication = UnauthenticatedSdkHttp | BearerSdkHttp | HeaderTokenSdkHttp | OAuth2SdkHttp


def authentication_metadata(authentication: SdkHttpAuthentication) -> SdkHttpAuthenticationMetadata:
    return SdkHttpAuthenticationMetadata.model_validate(authentication, from_attributes=True)


def accepts_metadata(target: ManagedHttpTargetDeclaration, metadata: SdkHttpAuthenticationMetadata) -> bool:
    if not accepts_authentication(target, metadata.authentication_type):
        return False
    if metadata.authentication_type == "oauth2":
        return metadata.token_endpoint is not None and set(target.scopes).issubset(metadata.scopes)
    return not target.scopes and metadata.token_endpoint is None and not metadata.scopes


def accepts_credentials(target: ManagedHttpTargetDeclaration, authentication: SdkHttpAuthentication) -> bool:
    if not accepts_metadata(target, authentication_metadata(authentication)):
        return False
    if isinstance(authentication, HeaderTokenSdkHttp):
        return authentication.header_tokens.keys() == target.token_headers.keys()
    return True


class SdkHttpAuthenticationErrorCode(StrEnum):
    STALE = "sdk_http_authentication_revision_stale"
    TARGET_UNDECLARED = "sdk_http_target_undeclared"
    TYPE_MISMATCH = "sdk_http_authentication_type_mismatch"
    SECRET_UNAVAILABLE = "sdk_http_authentication_secret_unavailable"
    WRITE_UNCONFIRMED = "sdk_http_authentication_write_unconfirmed"


class SdkHttpAuthenticationError(Exception):
    def __init__(self, code: SdkHttpAuthenticationErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


class SdkHttpAuthorizationUnavailable(Exception):
    pass


@dataclass(frozen=True, slots=True)
class VersionedSdkHttpAuthentication:
    authentication: SdkHttpAuthenticationMetadata
    version: UUID
    available: bool


@dataclass(frozen=True, slots=True)
class SdkHttpAuthenticationSnapshot:
    pin: EffectiveSdkPin
    targets: tuple[ManagedHttpTargetDeclaration, ...]
    configured: Mapping[str, VersionedSdkHttpAuthentication]

    @property
    def active_revision_id(self) -> UUID:
        return self.pin.revision.revision_id

    @property
    def ready(self) -> bool:
        return bindings_ready(self.targets, self.configured)


@dataclass(frozen=True, slots=True)
class SdkHttpAuthenticationKey:
    connector_id: UUID
    expected_active_revision_id: UUID
    target_id: str
