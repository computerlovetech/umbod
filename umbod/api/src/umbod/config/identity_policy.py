from enum import Enum

from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER
from umbod.core.group_grants.registry import IdentityRegistrations, configured_identities

from .app import AppConfig, RuntimeConfig


class IdentitySource(Enum):
    CONFIGURED = "configured"


def application_identities(settings: AppConfig) -> IdentityRegistrations:
    upstream = settings.admin_authentication.mode == "jwt" or settings.mcp.auth_mode == "oidc"
    return configured_identities(settings.oidc.issuer_url if upstream else "")


def local_development_runtime(runtime: RuntimeConfig) -> bool:
    return runtime.profile == "local" and runtime.auth == "dev"


def local_development_identity_enabled(settings: AppConfig) -> bool:
    return (
        local_development_runtime(settings.runtime)
        and settings.admin_authentication.mode == "simulation"
        and settings.admin_authentication.environment == "development"
        and bool(settings.admin_authentication.simulated_user_id)
        and settings.admin_authentication.simulated_user_id == settings.admin_authentication.simulated_user_id.strip()
    )


def filesystem_managed_issuer(settings: AppConfig) -> str:
    if local_development_identity_enabled(settings):
        return LOCAL_DEVELOPMENT_ISSUER
    return settings.oidc.issuer_url
