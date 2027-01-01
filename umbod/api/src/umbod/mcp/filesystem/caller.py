from dataclasses import dataclass

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import get_access_token

from umbod.config import AppConfig
from umbod.config.identity_policy import local_mcp_simulation_enabled
from umbod.core.callers import (
    LOCAL_SIMULATION_ISSUER, AuthenticationProvenance, CallerContext, CallerSnapshot, DeclaredIssuer,
    GroupMembership, LegacyGroupClaimPolicy, SubjectIdentity,
)
from umbod.core.filesystem import Principal, PrincipalType
from umbod.core.filesystem.authorization import (
    FilesystemIdentityResolver, LocalSimulationIdentityResolver, VerifiedIdentityResolver,
)
from umbod.core.filesystem.authorization.errors import PermissionDenied
from umbod.core.filesystem.authorization.managed import FilesystemCaller, ManagedFilesystemCaller
from umbod.core.filesystem.activation import filesystem_activation
from umbod.core.group_grants.registry import GrantTargetNotFound, GrantTargetRegistry
from umbod.core.persistence import Database, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.system_settings.store import read_settings_in_session
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, is_managed_access_token
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider
from umbod.mcp.auth.membership import McpAccessTokenAvailability, capture_mcp_caller, verified_grant_context
from umbod.mcp.connector_scope import current_request_connector_scope

from .ports import FilesystemCallerCapture, FilesystemGroupClaimFields


@dataclass(frozen=True, slots=True)
class PublicFilesystemCallers:
    server: FastMCP
    auth: PublicManagedMultiAuth
    issuer: str
    humans: FilesystemCallerCapture
    database: Database

    def capture(self) -> FilesystemCaller:
        token = get_access_token()
        if self.server.auth is not self.auth:
            raise PermissionDenied()
        if token is None or not is_managed_access_token(self.auth, token):
            return self.humans.capture()
        context = verified_grant_context(self.server, token)
        if context is None or not self.issuer.strip() or current_request_connector_scope():
            raise PermissionDenied()
        return ManagedFilesystemCaller(context.credential, self.auth.registry, self.issuer)

    async def enabled(self, caller: ManagedFilesystemCaller) -> bool:
        target = caller.credential.target
        try:
            caller.registry.require_recipient(target, "filesystem")
            async with self.database.read_session() as session:
                return (
                    (await read_settings_in_session(session)).mcp_filesystem_enabled
                    and (await filesystem_activation(session, target, registry=caller.registry))[0]
                )
        except (GrantTargetNotFound, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, ValueError):
            return False


class CurrentFilesystemCallerCapture:
    def __init__(
        self,
        server: FastMCP,
        claim_fields: FilesystemGroupClaimFields,
    ) -> None:
        self._server = server
        self._claim_fields = claim_fields

    def capture(self) -> CallerSnapshot:
        return self.capture_token(get_access_token() or McpAccessTokenAvailability.UNAVAILABLE)

    def capture_token(self, token: AccessToken | McpAccessTokenAvailability) -> CallerSnapshot:
        return capture_mcp_caller(
            self._server, token, self._claim_fields.claim_fields(), LegacyGroupClaimPolicy.RUNTIME,
        )


class LocalFilesystemCallerCapture:
    def __init__(
        self, transport_callers: CurrentFilesystemCallerCapture, subject: SubjectIdentity, groups: GroupMembership,
        provider: SingleTestUserOAuthProvider, test_bearer_token: str,
    ) -> None:
        self._provider = provider
        self._transport_callers = transport_callers
        self._test_bearer_token = test_bearer_token
        self._verified_caller = CallerContext(authentication=AuthenticationProvenance.LOCAL_TEST, subject=subject)
        self._simulation = CallerSnapshot(
            caller=CallerContext(authentication=AuthenticationProvenance.LOCAL_SIMULATION, subject=subject),
            groups=groups,
        )

    def capture(self) -> CallerSnapshot:
        token = get_access_token()
        caller = self._transport_callers.capture_token(token or McpAccessTokenAvailability.UNAVAILABLE)
        if token is not None and self._provider.is_local_session(token, self._test_bearer_token) and caller.caller == self._verified_caller:
            return self._simulation
        return caller


def configure_filesystem_identity(
    settings: AppConfig, server: FastMCP, claim_fields: FilesystemGroupClaimFields, *, registry: GrantTargetRegistry,
) -> tuple[FilesystemCallerCapture, FilesystemIdentityResolver]:
    callers = CurrentFilesystemCallerCapture(server, claim_fields)
    if not local_mcp_simulation_enabled(settings) or type(server.auth) is not SingleTestUserOAuthProvider:
        return callers, VerifiedIdentityResolver(registry=registry)
    auth = settings.admin_authentication
    subject = SubjectIdentity(issuer=DeclaredIssuer(value=LOCAL_SIMULATION_ISSUER), subject=auth.simulated_user_id)
    groups = GroupMembership(group_ids=(auth.required_membership,) if (
        auth.simulated_admin and auth.membership_claim == settings.mcp.permission_group_claim
    ) else ())
    return LocalFilesystemCallerCapture(
        callers, subject, groups, server.auth, settings.mcp.test_bearer_token,
    ), LocalSimulationIdentityResolver(
        Principal(type=PrincipalType.USER, issuer=LOCAL_SIMULATION_ISSUER, id=auth.simulated_user_id),
    )
