from collections.abc import Mapping

from fastmcp.server.dependencies import get_access_token, get_http_request, get_server

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.callers import AuthenticationProvenance
from umbod.mcp.auth.caller import authentication_provenance_for_token, get_caller_context
from umbod.mcp.auth.groups import capture_mcp_administrator_groups
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST, current_request_connector_scope


def current_administrator_is_verified() -> bool:
    return get_caller_context(get_server()).is_verified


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
    if token is None:
        return {}
    try:
        provider = get_server().auth
    except RuntimeError:
        return {}
    authentication = authentication_provenance_for_token(provider, token)
    if authentication in {AuthenticationProvenance.AGENT_CREDENTIAL, AuthenticationProvenance.UNAVAILABLE}:
        return {}
    claims = getattr(token, "claims", {})
    return claims if isinstance(claims, Mapping) else {}
