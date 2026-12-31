from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException

from umbod.config import AppConfig
from umbod.config.identity_policy import local_development_identity_enabled, local_development_runtime
from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.callers import (
    LOCAL_DEVELOPMENT_ISSUER,
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
)
from umbod.rest.instance_configuration.dependencies import get_app_config

from .deps import get_caller_context, get_verified_administrator


@dataclass(frozen=True)
class ManagedAdministrator:
    principal: AdministratorPrincipal
    can_edit_opt_ins: bool


def get_managed_administrator(
    administrator: Annotated[AdministratorPrincipal, Depends(get_verified_administrator)],
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    config: Annotated[AppConfig, Depends(get_app_config)],
) -> ManagedAdministrator:
    authentication = config.admin_authentication
    AdministratorAccess(authentication.required_membership).require(administrator)
    if caller.is_verified:
        return ManagedAdministrator(administrator, can_edit_opt_ins=True)
    if (
        caller.authentication is AuthenticationProvenance.LOCAL_SIMULATION
        and local_development_identity_enabled(config)
        and authentication.simulated_admin
        and caller.subject == SubjectIdentity(
            issuer=DeclaredIssuer(value=LOCAL_DEVELOPMENT_ISSUER),
            subject=authentication.simulated_user_id,
        )
    ):
        return ManagedAdministrator(administrator, can_edit_opt_ins=True)
    if (
        caller.authentication is AuthenticationProvenance.LOCAL_SEMANTIC
        and local_development_runtime(config.runtime)
        and authentication.mode == "jwt"
        and authentication.environment == "development"
    ):
        return ManagedAdministrator(administrator, can_edit_opt_ins=False)
    raise HTTPException(status_code=401, detail="Unauthorized")


ManagedAdministratorDependency = Annotated[ManagedAdministrator, Depends(get_managed_administrator)]


def require_managed_editor(access: ManagedAdministratorDependency) -> AdministratorPrincipal:
    if not access.can_edit_opt_ins:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return access.principal
