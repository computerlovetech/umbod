from enum import Enum

from umbod.core.callers import LOCAL_SIMULATION_ISSUER
from umbod.core.group_grants.registry import IdentityRegistrations, configured_identities

from .app import AppConfig, RuntimeConfig


class IdentitySource(Enum):
    CONFIGURED = "configured"


def application_identities(settings: AppConfig) -> IdentityRegistrations:
    upstream = settings.admin_authentication.mode == "jwt" or settings.mcp.auth_mode == "oidc"
    return configured_identities(settings.oidc.issuer_url if upstream else "")


def local_simulation_runtime(runtime: RuntimeConfig) -> bool:
    return runtime.profile == "local" and runtime.auth == "simulation"


def local_simulation_identity_enabled(settings: AppConfig) -> bool:
    return (
        local_simulation_runtime(settings.runtime)
        and settings.admin_authentication.mode == "simulation"
        and settings.admin_authentication.environment == "local"
        and bool(settings.admin_authentication.simulated_user_id)
        and settings.admin_authentication.simulated_user_id == settings.admin_authentication.simulated_user_id.strip()
    )


def local_mcp_simulation_enabled(settings: AppConfig) -> bool:
    return local_simulation_identity_enabled(settings) and settings.mcp.auth_mode == "single_test_user"


def filesystem_managed_issuer(settings: AppConfig) -> str:
    if local_simulation_identity_enabled(settings):
        return LOCAL_SIMULATION_ISSUER
    return settings.oidc.issuer_url
