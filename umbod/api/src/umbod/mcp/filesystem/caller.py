from dataclasses import dataclass

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token

from umbod.config import AppConfig
from umbod.config.identity_policy import local_development_identity_enabled
from umbod.core.callers import (
    LOCAL_DEVELOPMENT_ISSUER, AuthenticationProvenance, CallerContext, CallerSnapshot, DeclaredIssuer,
    GroupMembership, LegacyGroupClaimPolicy, SubjectIdentity,
)
from umbod.core.filesystem import Principal, PrincipalType
from umbod.core.filesystem.authorization import (
    FilesystemIdentityResolver, LocalDevelopmentIdentityResolver, VerifiedIdentityResolver,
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
        return capture_mcp_caller(
            self._server, get_access_token() or McpAccessTokenAvailability.UNAVAILABLE, self._claim_fields.claim_fields(), LegacyGroupClaimPolicy.RUNTIME,
        )


class PackagedLocalFilesystemCallerCapture:
    def __init__(
        self, transport_callers: CurrentFilesystemCallerCapture, subject: SubjectIdentity, groups: GroupMembership,
        test_bearer_token: str,
    ) -> None:
        self._transport_callers = transport_callers
        self._test_bearer_token = test_bearer_token
        self._verified_caller = CallerContext(authentication=AuthenticationProvenance.LOCAL_TEST, subject=subject)
        self._simulation = CallerSnapshot(
            caller=CallerContext(authentication=AuthenticationProvenance.LOCAL_SIMULATION, subject=subject),
            groups=groups,
        )

    def capture(self) -> CallerSnapshot:
        caller = self._transport_callers.capture()
        token = get_access_token()
        if token is not None and token.token != self._test_bearer_token and caller.caller == self._verified_caller:
            return self._simulation
        return caller


def configure_filesystem_identity(
    settings: AppConfig, server: FastMCP, claim_fields: FilesystemGroupClaimFields, *, registry: GrantTargetRegistry,
) -> tuple[FilesystemCallerCapture, FilesystemIdentityResolver]:
    callers = CurrentFilesystemCallerCapture(server, claim_fields)
    if not (
        settings.mcp.packaged_local_mode
        and local_development_identity_enabled(settings)
        and settings.mcp.auth_mode == "single_test_user"
        and type(server.auth) is SingleTestUserOAuthProvider
    ):
        return callers, VerifiedIdentityResolver(registry=registry)
    auth = settings.admin_authentication
    subject = SubjectIdentity(issuer=DeclaredIssuer(value=LOCAL_DEVELOPMENT_ISSUER), subject=auth.simulated_user_id)
    groups = GroupMembership(group_ids=(auth.required_membership,) if (
        auth.simulated_admin and auth.membership_claim == settings.mcp.permission_group_claim
    ) else ())
    return PackagedLocalFilesystemCallerCapture(
        callers, subject, groups, settings.mcp.test_bearer_token,
    ), LocalDevelopmentIdentityResolver(
        Principal(type=PrincipalType.USER, issuer=LOCAL_DEVELOPMENT_ISSUER, id=auth.simulated_user_id),
    )
