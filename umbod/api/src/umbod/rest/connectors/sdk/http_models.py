from dataclasses import replace
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, WithJsonSchema
from pydantic_core import ErrorDetails

from umbod.proxies import Model
from umbod.core.connectors.sdk.managed.target_binding_store import RemoveBinding
from umbod.core.connectors.sdk.managed.http_inventory import MAX_HTTP_TARGETS
from umbod.core.connectors.sdk.managed.http_authentication import (
    SdkHttpAuthenticationError, SdkHttpAuthenticationErrorCode, BearerSdkHttp, HeaderTokenSdkHttp, OAuth2SdkHttp, SdkHttpAuthentication,
    SdkHttpAuthenticationMetadata, SdkHttpAuthenticationSnapshot, SdkHttpOrigin,
    SdkOAuth2Scopes, SdkTokenEndpoint, UnauthenticatedSdkHttp,
)
from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision, RevisionDependencies
from umbod.core.connectors.sdk.managed.revision_review import SdkRevisionReviewReport
from umbod.core.connectors.sdk.setup.models import HttpTargetReview

from umbod.core.connectors.sdk.managed.readiness_ports import TargetSnapshot
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable

from .request_body import MAX_AUTHENTICATION_BYTES, CanonicalId


MAX_HTTP_BYTES = MAX_HTTP_TARGETS * MAX_AUTHENTICATION_BYTES
_AUTHENTICATION_ERROR_STATUS = {
    SdkHttpAuthenticationErrorCode.STALE: 409,
    SdkHttpAuthenticationErrorCode.TYPE_MISMATCH: 422,
    SdkHttpAuthenticationErrorCode.TARGET_UNDECLARED: 404,
    SdkHttpAuthenticationErrorCode.SECRET_UNAVAILABLE: 503,
    SdkHttpAuthenticationErrorCode.WRITE_UNCONFIRMED: 503,
}


def authentication_error(error: SdkHttpAuthenticationError) -> tuple[int, str]:
    return _AUTHENTICATION_ERROR_STATUS[error.code], error.code.value


TargetAuthentication = Annotated[
    SdkHttpAuthentication,
    Field(discriminator="authentication_type"),
    WithJsonSchema({"oneOf": [
        UnauthenticatedSdkHttp.model_json_schema(),
        BearerSdkHttp.model_json_schema(),
        HeaderTokenSdkHttp.model_json_schema(),
        OAuth2SdkHttp.model_json_schema(),
    ]}),
]


class HttpChanges(Model):
    expected_http_versions: dict[
        Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")], CanonicalId,
    ] = Field(default_factory=dict, max_length=MAX_HTTP_TARGETS)
    http_targets: dict[
        Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")], TargetAuthentication | Literal[None],
    ] = Field(max_length=MAX_HTTP_TARGETS, repr=False)

    def http_changes(self) -> dict[str, SdkHttpAuthentication | RemoveBinding]:
        return {
            name: value if value is not None else RemoveBinding.REMOVE
            for name, value in self.http_targets.items()
        }


class HttpApproval(Model):
    http_targets: dict[
        Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")], TargetAuthentication,
    ] = Field(max_length=MAX_HTTP_TARGETS, repr=False)


class HttpReview(Model):
    http_targets: tuple[HttpTargetReview, ...]


class HttpReplacements(Model):
    http_authentication: dict[
        Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")], TargetAuthentication,
    ] = Field(default_factory=dict, max_length=MAX_HTTP_TARGETS, repr=False)

    def apply_http(self, command: ApplySdkRevision) -> ApplySdkRevision:
        return replace(command, http_authentication=self.http_authentication)

    def http_bytes(self) -> int:
        return len(self.http_authentication) * MAX_AUTHENTICATION_BYTES


class HttpDependencies(Model):
    dependencies: RevisionDependencies | Literal[None] = Field(default=None, exclude_if=lambda value: value is None)


def dependencies(report: SdkRevisionReviewReport[RevisionDependencies]) -> HttpDependencies:
    return HttpDependencies(dependencies=report.dependencies if isinstance(report.dependencies, RevisionDependencies) else None)


_APPROVAL_FIELDS = frozenset({"origin", "authentication_type", "bearer_token", "header_tokens", "token_endpoint", "client_id", "client_secret", "scopes"})
_DISCRIMINATOR_ERRORS = frozenset({"union_tag_invalid", "union_tag_not_found"})


def error_locations(issues: list[ErrorDetails], known_targets: set[str]) -> set[tuple[str, ...]]:
    fields: set[tuple[str, ...]] = set()
    for issue in issues:
        match issue["loc"]:
            case ("http_targets", str(target_id)) if target_id in known_targets and issue["type"] in _DISCRIMINATOR_ERRORS:
                fields.add(("http_targets", target_id, "authentication_type"))
            case ("http_targets", str(target_id), "none" | "bearer" | "header_token" | "oauth2", str(field), *_) if target_id in known_targets and field in _APPROVAL_FIELDS:
                fields.add(("http_targets", target_id, field))
    return fields


class StaticAuthenticationMetadata(Model):
    origin: SdkHttpOrigin
    authentication_type: Literal["none", "bearer", "header_token"]


class OAuth2AuthenticationMetadata(Model):
    origin: SdkHttpOrigin
    authentication_type: Literal["oauth2"]
    token_endpoint: SdkTokenEndpoint
    scopes: SdkOAuth2Scopes


def _metadata_response(metadata: SdkHttpAuthenticationMetadata) -> StaticAuthenticationMetadata | OAuth2AuthenticationMetadata | None:
    if metadata.authentication_type == "oauth2":
        if metadata.token_endpoint is None:
            return None
        return OAuth2AuthenticationMetadata.model_validate(metadata, from_attributes=True)
    return StaticAuthenticationMetadata(origin=metadata.origin, authentication_type=metadata.authentication_type)


class SdkHttpAuthenticationTargetResponse(Model):
    target_id: str
    description: str
    token_headers: dict[str, str]
    authentication_requirement: Literal["unspecified", "none", "bearer", "oauth2"]
    scopes: SdkOAuth2Scopes
    authentication: StaticAuthenticationMetadata | OAuth2AuthenticationMetadata | Literal[None]
    version: UUID | Literal[None] = Field(exclude_if=lambda value: value is None)
    credentials_unavailable: bool = Field(exclude_if=lambda value: not value)


class SdkHttpAuthenticationResponse(Model):
    active_revision_id: UUID
    targets: tuple[SdkHttpAuthenticationTargetResponse, ...]


class HttpInspection(Model):
    http_authentication: SdkHttpAuthenticationResponse


def inspection(snapshot: TargetSnapshot) -> HttpInspection:
    if not isinstance(snapshot, SdkHttpAuthenticationSnapshot):
        raise ManagedCatalogUnavailable()
    return HttpInspection(http_authentication=http_authentication_response(snapshot))


def http_authentication_response(snapshot: SdkHttpAuthenticationSnapshot) -> SdkHttpAuthenticationResponse:
    return SdkHttpAuthenticationResponse(
        active_revision_id=snapshot.active_revision_id,
        targets=tuple(
            SdkHttpAuthenticationTargetResponse(
                target_id=target.target_id, description=target.description, token_headers=target.token_headers,
                authentication_requirement=target.authentication, scopes=target.scopes,
                authentication=(
                    _metadata_response(snapshot.configured[target.target_id].authentication)
                    if target.target_id in snapshot.configured and snapshot.configured[target.target_id].available else None
                ),
                version=snapshot.configured[target.target_id].version if target.target_id in snapshot.configured else None,
                credentials_unavailable=target.target_id in snapshot.configured and not snapshot.configured[target.target_id].available,
            )
            for target in snapshot.targets
        ),
    )
