import re
from datetime import datetime, timedelta
from collections.abc import Callable
from ...personal.oauth.applications import (
    OAuthApplicationBinding,
    PersonalOAuthApplicationStore,
    ResolveOAuthApplication,
)
from typing import Literal
from urllib.parse import urlencode

import anyio
from pydantic import ConfigDict, SecretStr

from ...personal.oauth.grants import (
    AbsentPersonalRefreshToken,
    ExpiringPersonalToken,
    PersonalOAuthGrant,
    PresentPersonalRefreshToken,
    UnknownPersonalTokenLifetime,
    authorize_personal_grant,
)
from ...personal.connections import Authorized
from umbod.proxies import Model
from umbod.core.invocation.diagnostics import DownstreamHttpResponse, NoDownstreamResponse
from .failure import OAuthOperationProgress, oauth_failure_boundary, rejected_response, request_with_progress
from ...personal.oauth.refresh import (
    PersonalOAuthRefreshDenied,
    PersonalOAuthRefreshTemporary,
    PersonalOAuthRefreshUncertain,
    PersonalOAuthRefreshUnsupported,
    RefreshPersonalOAuth,
)
from ...personal.oauth.configuration import PreconfiguredConfidentialOAuthClient, parse_oauth_scopes
from .network import OAuthRequestNotSent
from .refresh_logging import private_refresh_network_logs
from .callback import CallbackURLPolicy, validate_callback_url
from .transport import (
    BasicOAuthHttpAuthentication,
    NoOAuthHttpAuthentication,
    OAuthHttpAuthentication,
    OAuthHttpRequest,
    OAuthHttpResponse,
    OAuthHttpTransport,
)
from .validation import TokenResponse, parse_json, validated_url


class _TokenEndpointError(Model):
    model_config = ConfigDict(strict=True)

    error: Literal["invalid_grant", "invalid_client"]
    error_description: str = ""
    error_uri: str = ""


def _definitive_denial(status: int, raw: dict[str, object]) -> bool:
    if status not in (400, 401) or any(key in raw for key in ("access_token", "refresh_token", "token_type", "expires_in", "scope")):
        return False
    error = _TokenEndpointError.model_validate(raw)
    return all(
        re.fullmatch(r"[\x20-\x21\x23-\x5b\x5d-\x7e]*", value)
        for value in (error.error_description, error.error_uri)
    )


class StoredPersonalOAuthRefreshProvider:
    def __init__(self, callback_policy: CallbackURLPolicy, transport: OAuthHttpTransport, applications: PersonalOAuthApplicationStore, clock: Callable[[], datetime]) -> None:
        self._callback_policy = callback_policy
        self._transport = transport
        self._applications = applications
        self._clock = clock

    async def refresh(self, command: RefreshPersonalOAuth) -> Authorized:
        progress = OAuthOperationProgress("refresh")
        try:
            with private_refresh_network_logs(), anyio.fail_after(command.timeout_seconds):
                return await self._refresh(command, progress)
        except (PersonalOAuthRefreshDenied, PersonalOAuthRefreshTemporary) as error:
            failure: PersonalOAuthRefreshDenied | PersonalOAuthRefreshTemporary | PersonalOAuthRefreshUncertain = error
        except Exception as error:
            failure = PersonalOAuthRefreshUncertain(progress.failure_evidence(error))
        raise failure from None

    async def _refresh(self, command: RefreshPersonalOAuth, progress: OAuthOperationProgress) -> Authorized:
        grant = PersonalOAuthGrant.model_validate(command.grant.model_dump())
        policy = command.policy
        client = policy.client
        method = client.token_endpoint_auth_method if client.kind in ("preconfigured_confidential", "dynamic_confidential") else "none"
        if (
            client.kind == "dynamic_public"
            or grant.client_mode != client.kind
            or grant.token_endpoint_auth_method != method
            or grant.configuration_revision != policy.revision
            or grant.requested_scopes != policy.requested_scopes
            or not isinstance(grant.refresh_token, PresentPersonalRefreshToken)
            or grant.issued_at > command.now
        ):
            raise ValueError("Unsupported refresh binding")
        if client.kind == "dynamic_confidential":
            if grant.application_reference.kind != "registered":
                raise ValueError("Application store required")
            if client.approved_issuers and grant.issuer not in client.approved_issuers:
                raise ValueError("Unsupported refresh issuer")
            application = await self._applications.resolve(ResolveOAuthApplication(
                reference=grant.application_reference, client_id=grant.client_id,
                binding=OAuthApplicationBinding(
                    connector_id=grant.key.connector_id, configuration_revision=policy.revision,
                    issuer=grant.issuer, resource=grant.resource, redirect_uri=grant.redirect_uri,
                    token_endpoint=grant.token_endpoint, requested_scopes=policy.requested_scopes,
                    token_endpoint_auth_method=client.token_endpoint_auth_method,
                ),
            ))
            lifetime = application.credentials.lifetime
            if lifetime.kind == "expiring" and lifetime.expires_at <= max(command.now, self._clock()):
                raise ValueError("Expired application credentials")
            client = PreconfiguredConfidentialOAuthClient(
                issuer_url=grant.issuer, client_id=grant.client_id,
                client_secret=application.credentials.client_secret, token_endpoint_auth_method=client.token_endpoint_auth_method,
            )
        if grant.client_id != client.client_id or grant.issuer != client.issuer_url:
            raise ValueError("Unsupported refresh binding")
        validate_callback_url(grant.redirect_uri, self._callback_policy)
        for url in (grant.issuer, grant.resource, grant.token_endpoint):
            validated_url(url)
        parameters = {
            "grant_type": "refresh_token",
            "refresh_token": grant.refresh_token.token.get_secret_value(),
            "resource": grant.resource,
        }
        authentication: OAuthHttpAuthentication = NoOAuthHttpAuthentication()
        if client.kind == "preconfigured_confidential" and method == "client_secret_basic":
            authentication = BasicOAuthHttpAuthentication(client_id=SecretStr(client.client_id), client_secret=client.client_secret)
        else:
            parameters["client_id"] = grant.client_id
            if client.kind == "preconfigured_confidential":
                parameters["client_secret"] = client.client_secret.get_secret_value()
        with oauth_failure_boundary("refresh", NoDownstreamResponse()):
            request = OAuthHttpRequest(
                method="POST", url=grant.token_endpoint, body=SecretStr(urlencode(parameters)),
                content_type="application/x-www-form-urlencoded", authentication=authentication,
            )
            try:
                response = await request_with_progress(self._transport, request, progress, "refresh")
            except OAuthRequestNotSent as error:
                raise PersonalOAuthRefreshTemporary(error.evidence) from None
        return _authorize_refresh_response(command, grant, response)


def _authorize_refresh_response(
    command: RefreshPersonalOAuth, grant: PersonalOAuthGrant, response: OAuthHttpResponse,
) -> Authorized:
    if not 200 <= response.status < 300:
        evidence = rejected_response("refresh", response.status).evidence
        try:
            raw = parse_json(response.body)
            denied = _definitive_denial(response.status, raw)
        except (ValueError, TypeError):
            denied = False
        if denied:
            if raw["error"] == "invalid_client":
                raise PersonalOAuthRefreshUnsupported(evidence)
            raise PersonalOAuthRefreshDenied(evidence)
        raise PersonalOAuthRefreshUncertain(evidence)
    with oauth_failure_boundary("refresh", DownstreamHttpResponse(status_code=response.status)):
        raw = parse_json(response.body)
        token = TokenResponse.model_validate(raw)
        if "error" in raw or token.token_type.lower() != "bearer" or ("expires_in" in raw and token.expires_in <= 0):
            raise ValueError("Unsupported refresh response")
        scopes = parse_oauth_scopes(token.scope) if "scope" in raw else grant.granted_scopes
        if not set(scopes).issubset(grant.granted_scopes):
            raise ValueError("Expanded refresh scopes")
        lifetime = (
            ExpiringPersonalToken(expires_at=command.now + timedelta(seconds=token.expires_in))
            if "expires_in" in raw else UnknownPersonalTokenLifetime()
        )
        refresh_token = PresentPersonalRefreshToken(token=token.refresh_token) if "refresh_token" in raw else grant.refresh_token
        if grant.client_mode == "preconfigured_public" and refresh_token == grant.refresh_token:
            refresh_token = AbsentPersonalRefreshToken()
        renewed = PersonalOAuthGrant.model_validate({
            **grant.model_dump(),
            "issued_at": command.now,
            "lifetime": lifetime,
            "access_token": token.access_token,
            "refresh_token": refresh_token,
            "granted_scopes": scopes,
        })
        return authorize_personal_grant(renewed)
