from umbod.core.connectors.downstream_setup_schema import (
    ConcreteAuthentication, CredentialAction, NoAuthentication, OAuthAuthentication, Proposal, SetupAuthentication, StaticAuthentication,
    UnspecifiedAuthentication,
)

from ..models import ConnectorDefinition, OAuthConnectorDefinition, StaticBearerConnectorDefinition
from .models import safe_review_endpoint

__all__ = [
    "ConcreteAuthentication", "CredentialAction", "NoAuthentication", "OAuthAuthentication", "SetupAuthentication", "StaticAuthentication",
    "UnspecifiedAuthentication", "authentication_for", "allows_update",
]


def authentication_for(definition: ConnectorDefinition) -> ConcreteAuthentication:
    if isinstance(definition, StaticBearerConnectorDefinition):
        return StaticAuthentication(
            auth_type="static_bearer", header_type=definition.header_type,
            custom_header_name=definition.custom_header_name or "",
        )
    if isinstance(definition, OAuthConnectorDefinition):
        return OAuthAuthentication(auth_type="oauth", authorization_mode=definition.authorization_mode)
    return NoAuthentication(auth_type="none")


def allows_update(proposal: Proposal, current: ConnectorDefinition) -> bool:
    if current.is_personal or current.connector_id != proposal.connector_id or not safe_review_endpoint(current.endpoint_url):
        return False
    if current.auth_type == "oauth" and proposal.credential_action != "preserve":
        return False
    auth = proposal.authentication
    if proposal.credential_action == "replace":
        return isinstance(auth, StaticAuthentication) and (auth.header_type != "custom" or bool(auth.custom_header_name))
    if proposal.credential_action == "remove":
        return current.auth_type == "static_bearer" and isinstance(auth, NoAuthentication)
    if current.auth_type != "none" and proposal.endpoint_url and proposal.endpoint_url != current.endpoint_url:
        return False
    return isinstance(auth, UnspecifiedAuthentication) or auth == authentication_for(current)
