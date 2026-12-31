from collections.abc import Mapping
from typing import Literal

from fastmcp.server.dependencies import get_access_token, get_http_request, get_server

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.skills.ownership import setup_owner
from umbod.core.callers import AuthenticationProvenance, SubjectIdentity, UnavailableIssuer
from umbod.mcp.auth.caller import authentication_provenance_for_token, get_caller_context, verified_author_context
from umbod.mcp.auth.group_scope import AllMcpGroups
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken
from umbod.mcp.auth.groups import capture_mcp_administrator_groups
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST, current_request_connector_scope


def current_administrator_is_verified() -> bool:
    return get_caller_context(get_server()).is_verified


def current_skill_setup_owner() -> str | Literal[False]:
    server = get_server()
    caller = get_caller_context(server)
    if caller.is_verified and isinstance(caller.subject, SubjectIdentity) and isinstance(caller.subject.issuer, UnavailableIssuer):
        caller = verified_author_context(server.auth, get_access_token())
    return setup_owner(caller)


def current_administrator_principal(membership_claim: str) -> AdministratorPrincipal:
    membership = capture_mcp_administrator_groups(current_administrator_claims(), membership_claim)
    return AdministratorPrincipal(memberships=membership.group_ids)


def _connector_scoped() -> bool:
    if current_request_connector_scope():
        return True
    try:
        return bool(get_http_request().scope.get(CONNECTOR_SCOPED_HTTP_REQUEST))
    except RuntimeError:
        return False


def current_administrator_claims() -> Mapping[str, object]:
    if _connector_scoped():
        return {}
    token = get_access_token()
    if token is None or (isinstance(token, GroupScopedAccessToken) and not isinstance(token.group_scope, AllMcpGroups)):
        return {}
    try:
        provider = get_server().auth
    except RuntimeError:
        return {}
    authentication = authentication_provenance_for_token(provider, token)
    if authentication in {AuthenticationProvenance.MANAGED_CREDENTIAL, AuthenticationProvenance.UNAVAILABLE}:
        return {}
    claims = getattr(token, "claims", {})
    return claims if isinstance(claims, Mapping) else {}
