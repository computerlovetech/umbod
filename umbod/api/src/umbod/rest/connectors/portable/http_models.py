from dataclasses import replace
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, TypeAdapter, WithJsonSchema
from pydantic_core import ErrorDetails

from umbod.proxies import Model
from umbod.core.connectors.portable.managed.http_inventory import MAX_HTTP_TARGETS
from umbod.core.connectors.portable.managed.http_authentication import (
    PortableHttpAuthenticationError, PortableHttpAuthenticationErrorCode, BearerPortableHttp, HeaderTokenPortableHttp, OAuth2PortableHttp, PortableHttpAuthentication,
    PortableHttpAuthenticationMetadata, PortableHttpAuthenticationSnapshot, PortableHttpOrigin,
    PortableOAuth2Scopes, PortableTokenEndpoint, UnauthenticatedPortableHttp,
)
from umbod.core.connectors.portable.managed.http_revision import RevisionDependencies
from umbod.core.connectors.portable.managed.revision_application import ApplyPortableRevision
from umbod.core.connectors.portable.managed.revision_review import PortableRevisionReviewReport
from umbod.core.connectors.portable.setup.models import HttpTargetReview

from .request_body import MAX_AUTHENTICATION_BYTES


MAX_HTTP_BYTES = MAX_HTTP_TARGETS * MAX_AUTHENTICATION_BYTES
_AUTHENTICATION_ERROR_STATUS = {
    PortableHttpAuthenticationErrorCode.STALE: 409,
    PortableHttpAuthenticationErrorCode.TYPE_MISMATCH: 422,
    PortableHttpAuthenticationErrorCode.TARGET_UNDECLARED: 404,
    PortableHttpAuthenticationErrorCode.SECRET_UNAVAILABLE: 503,
    PortableHttpAuthenticationErrorCode.WRITE_UNCONFIRMED: 503,
}


def authentication_error(error: PortableHttpAuthenticationError) -> tuple[int, str]:
    return _AUTHENTICATION_ERROR_STATUS[error.code], error.code.value


TargetAuthentication = Annotated[
    PortableHttpAuthentication,
    Field(discriminator="authentication_type"),
    WithJsonSchema({"oneOf": [
        UnauthenticatedPortableHttp.model_json_schema(),
        BearerPortableHttp.model_json_schema(),
        HeaderTokenPortableHttp.model_json_schema(),
        OAuth2PortableHttp.model_json_schema(),
    ]}),
]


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

    def apply_http(self, command: ApplyPortableRevision) -> ApplyPortableRevision:
        return replace(command, http_authentication=self.http_authentication)

    def http_bytes(self) -> int:
        return len(self.http_authentication) * MAX_AUTHENTICATION_BYTES


class HttpDependencies(Model):
    dependencies: RevisionDependencies | Literal[None] = Field(default=None, exclude_if=lambda value: value is None)


def dependencies(report: PortableRevisionReviewReport) -> HttpDependencies:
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


class PutUnauthenticatedPortableHttpInput(UnauthenticatedPortableHttp):
    expected_active_revision_id: UUID = Field(strict=False)


class PutBearerPortableHttpInput(BearerPortableHttp):
    expected_active_revision_id: UUID = Field(strict=False)


class PutHeaderTokenPortableHttpInput(HeaderTokenPortableHttp):
    expected_active_revision_id: UUID = Field(strict=False)


class PutOAuth2PortableHttpInput(OAuth2PortableHttp):
    expected_active_revision_id: UUID = Field(strict=False)


PORTABLE_HTTP_AUTHENTICATION_INPUT = TypeAdapter(Annotated[
    PutUnauthenticatedPortableHttpInput | PutBearerPortableHttpInput | PutHeaderTokenPortableHttpInput | PutOAuth2PortableHttpInput,
    Field(discriminator="authentication_type"),
])


class StaticAuthenticationMetadata(Model):
    origin: PortableHttpOrigin
    authentication_type: Literal["none", "bearer", "header_token"]


class OAuth2AuthenticationMetadata(Model):
    origin: PortableHttpOrigin
    authentication_type: Literal["oauth2"]
    token_endpoint: PortableTokenEndpoint
    scopes: PortableOAuth2Scopes


def _metadata_response(metadata: PortableHttpAuthenticationMetadata) -> StaticAuthenticationMetadata | OAuth2AuthenticationMetadata | None:
    if metadata.authentication_type == "oauth2":
        if metadata.token_endpoint is None:
            return None
        return OAuth2AuthenticationMetadata.model_validate(metadata, from_attributes=True)
    return StaticAuthenticationMetadata(origin=metadata.origin, authentication_type=metadata.authentication_type)


class PortableHttpAuthenticationTargetResponse(Model):
    target_id: str
    description: str
    token_headers: dict[str, str]
    authentication_requirement: Literal["unspecified", "none", "bearer", "oauth2"]
    scopes: PortableOAuth2Scopes
    authentication: StaticAuthenticationMetadata | OAuth2AuthenticationMetadata | Literal[None]
    credentials_unavailable: bool = Field(exclude_if=lambda value: not value)


class PortableHttpAuthenticationResponse(Model):
    active_revision_id: UUID
    targets: tuple[PortableHttpAuthenticationTargetResponse, ...]


def http_authentication_response(snapshot: PortableHttpAuthenticationSnapshot) -> PortableHttpAuthenticationResponse:
    return PortableHttpAuthenticationResponse(
        active_revision_id=snapshot.active_revision_id,
        targets=tuple(
            PortableHttpAuthenticationTargetResponse(
                target_id=target.target_id, description=target.description, token_headers=target.token_headers,
                authentication_requirement=target.authentication, scopes=target.scopes,
                authentication=(
                    _metadata_response(snapshot.configured[target.target_id].authentication)
                    if target.target_id in snapshot.configured and snapshot.configured[target.target_id].available else None
                ),
                credentials_unavailable=target.target_id in snapshot.configured and not snapshot.configured[target.target_id].available,
            )
            for target in snapshot.targets
        ),
    )
