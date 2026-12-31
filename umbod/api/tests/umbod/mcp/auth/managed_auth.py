from dataclasses import replace
from unittest.mock import Mock

from fastmcp.server.auth import AuthProvider

from umbod.core.group_grants.contracts import BearerVerifier
from umbod.core.group_grants.registry import IdentityRegistration, IdentityRegistrations
from umbod.core.identity.agent_target import AGENT_IDENTITY
from umbod.core.persistence import Database
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, create_public_managed_auth


def managed_auth(
    oauth: AuthProvider, verify: BearerVerifier, *extensions: IdentityRegistration,
) -> PublicManagedMultiAuth:
    assert AGENT_IDENTITY.bearer is not None
    bearer = replace(AGENT_IDENTITY.bearer, verifier_factory=lambda database, registry: verify, legacy_client_id=False)
    identities = IdentityRegistrations((replace(AGENT_IDENTITY, bearer=bearer), *extensions))
    return create_public_managed_auth(oauth, Mock(spec=Database), identities)
