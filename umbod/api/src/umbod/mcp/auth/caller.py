from collections.abc import Mapping
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.dependencies import CurrentFastMCP
from fastmcp.server.auth.providers.auth0 import Auth0Provider
from fastmcp.server.auth.providers.azure import AzureProvider
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.dependencies import get_access_token

from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
    UnavailableIssuer,
    UnavailableSubject,
)
from umbod.mcp.auth.agent_tokens import effective_oauth_provider, is_managed_access_token
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider
from umbod.mcp.auth.scoped_oauth import ScopedAuth0Provider, ScopedAzureProvider, ScopedGoogleProvider


def caller_context_from_access_token(
    token: object, authentication: AuthenticationProvenance,
) -> CallerContext:
    if token is None:
        authentication = AuthenticationProvenance.UNAVAILABLE
    if authentication in {AuthenticationProvenance.MANAGED_CREDENTIAL, AuthenticationProvenance.UNAVAILABLE}:
        return CallerContext(authentication=authentication, subject=UnavailableSubject(kind="unavailable"))
    observed_claims = getattr(token, "claims", {})
    claims = observed_claims if isinstance(observed_claims, Mapping) else {}
    subject = claims.get("sub")
    issuer = claims.get("iss")
    return CallerContext(
        authentication=authentication,
        subject=SubjectIdentity(
            issuer=DeclaredIssuer(value=issuer)
            if isinstance(issuer, str)
            else UnavailableIssuer(kind="unavailable"),
            subject=subject,
        )
        if isinstance(subject, str)
        else UnavailableSubject(kind="unavailable"),
    )


def authentication_provenance(provider: object) -> AuthenticationProvenance:
    if type(provider) is SingleTestUserOAuthProvider:
        return AuthenticationProvenance.LOCAL_TEST
    if type(provider) in {GoogleProvider, AzureProvider, Auth0Provider, ScopedGoogleProvider, ScopedAzureProvider, ScopedAuth0Provider}:
        return AuthenticationProvenance.UPSTREAM_VERIFIED
    return AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED


def authentication_provenance_for_token(provider: object, token: object) -> AuthenticationProvenance:
    if token is None:
        return AuthenticationProvenance.UNAVAILABLE
    if is_managed_access_token(provider, token):
        return AuthenticationProvenance.MANAGED_CREDENTIAL
    effective_provider = effective_oauth_provider(provider, token)
    if effective_provider is None and provider is not None:
        return AuthenticationProvenance.UNAVAILABLE
    return authentication_provenance(effective_provider)


def verified_author_context(provider: object, token: object) -> CallerContext:
    caller = caller_context_from_access_token(token, authentication_provenance_for_token(provider, token))
    provider = effective_oauth_provider(provider, token)
    subject = caller.subject
    if (
        caller.authentication is AuthenticationProvenance.UPSTREAM_VERIFIED
        and type(provider) in (GoogleProvider, ScopedGoogleProvider)
        and isinstance(subject, SubjectIdentity)
        and isinstance(subject.issuer, UnavailableIssuer)
    ):
        return CallerContext(
            authentication=caller.authentication,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value="https://accounts.google.com"), subject=subject.subject),
        )
    return caller


def get_caller_context(server: Annotated[FastMCP, CurrentFastMCP()]) -> CallerContext:
    token = get_access_token()
    return caller_context_from_access_token(token, authentication_provenance_for_token(server.auth, token))
