import jwt

from umbod.config.app import UserProfileConfig
from umbod.config.operator import OperatorSettings
from umbod.config.personal_connection_policy import resolve_personal_connections_enabled
from umbod.core.callers import LOCAL_SIMULATION_ISSUER
from umbod.hosting.config import OIDC_AUTH_RECIPES

_VALID_PROFILES = ("local", "production")
_LOCAL_AUTH_RECIPES = ("none", *OIDC_AUTH_RECIPES)


def resolve_auth_recipe(operator: OperatorSettings) -> str:
    if operator.profile not in _VALID_PROFILES:
        raise ValueError(
            f"UMBOD_PROFILE must be one of {', '.join(_VALID_PROFILES)} (got '{operator.profile}')"
        )
    auth = operator.auth
    if auth == "dev":
        raise ValueError(
            "UMBOD_AUTH=dev was removed. Omit UMBOD_AUTH for Local or configure auth0, entra or google for Production."
        )
    if operator.profile == "local" and auth is None:
        return "simulation"
    recipes = _LOCAL_AUTH_RECIPES if operator.profile == "local" else OIDC_AUTH_RECIPES
    if auth is None or auth not in recipes:
        raise ValueError(
            f"UMBOD_AUTH must be one of {', '.join(recipes)} when UMBOD_PROFILE is {operator.profile}"
        )
    return auth


def _validate_oidc_recipe(operator: OperatorSettings, auth_recipe: str) -> None:
    if not operator.oidc_client_id.strip():
        raise ValueError(
            f"UMBOD_OIDC_CLIENT_ID is required for UMBOD_AUTH={auth_recipe}"
        )
    if auth_recipe == "auth0":
        if not operator.oidc_domain.strip() and not operator.oidc_config_url.strip():
            raise ValueError("UMBOD_OIDC_DOMAIN is required for UMBOD_AUTH=auth0")
        if not operator.oidc_audience.strip():
            raise ValueError("UMBOD_OIDC_AUDIENCE is required for UMBOD_AUTH=auth0")
        if not operator.oidc_client_secret.strip():
            raise ValueError(
                "UMBOD_OIDC_CLIENT_SECRET is required for UMBOD_AUTH=auth0"
            )
    if auth_recipe == "entra":
        if not operator.oidc_tenant_id.strip():
            raise ValueError("UMBOD_OIDC_TENANT_ID is required for UMBOD_AUTH=entra")
        if not operator.oidc_required_scopes:
            raise ValueError(
                "UMBOD_OIDC_REQUIRED_SCOPES is required for UMBOD_AUTH=entra"
            )
    if not operator.oidc_audience.strip():
        raise ValueError(f"UMBOD_OIDC_AUDIENCE is required for UMBOD_AUTH={auth_recipe}")
    issuer_derivable = auth_recipe == "auth0" and bool(operator.oidc_domain.strip())
    if not operator.oidc_issuer_url.strip() and not issuer_derivable:
        raise ValueError(
            f"UMBOD_OIDC_ISSUER_URL is required for UMBOD_AUTH={auth_recipe} when the issuer cannot be derived"
        )


def _validate_personal_connections(operator: OperatorSettings, auth_recipe: str) -> None:
    if not resolve_personal_connections_enabled(operator):
        return
    namespace = operator.personal_connections_identity_namespace
    if not namespace.strip() or namespace != namespace.strip():
        raise ValueError("UMBOD_PERSONAL_CONNECTIONS_IDENTITY_NAMESPACE is required")
    if auth_recipe == "none":
        raise ValueError("Personal connections require authenticated REST access")
    if auth_recipe == "simulation" and (
        not namespace.startswith("test:")
        or not namespace.removeprefix("test:").strip()
    ):
        raise ValueError(
            "Simulated personal connections require a test: identity namespace"
        )


def _validate_user_profile(operator: OperatorSettings, auth_recipe: str) -> None:
    profile = UserProfileConfig(
        mode=operator.user_profile_mode,
        jwt_header_name=operator.user_profile_jwt_header,
        name_claim=operator.user_profile_name_claim,
        email_claim=operator.user_profile_email_claim,
        picture_claim=operator.user_profile_picture_claim,
    )
    if profile.jwt_header_name.lower() == operator.admin_jwt_header_name.lower():
        raise ValueError("User profile and access JWT headers must be distinct")
    if profile.mode == "id_token" and (
        operator.profile != "production" or auth_recipe not in OIDC_AUTH_RECIPES
    ):
        raise ValueError("ID-token profiles require real production JWT authentication")


def _validate_distinct_ports(operator: OperatorSettings) -> None:
    ports = (
        ("UMBOD_REST_PORT", operator.rest_port),
        ("UMBOD_REST_METRICS_PORT", operator.rest_metrics_port),
        ("UMBOD_MCP_PORT", operator.mcp_port),
        ("UMBOD_MCP_METRICS_PORT", operator.mcp_metrics_port),
    )
    if operator.otlp_enabled:
        ports += (("UMBOD_OTLP_PORT", operator.otlp_port),)
    for index, (name, port) in enumerate(ports):
        for other_name, other_port in ports[index + 1 :]:
            if port == other_port:
                raise ValueError(f"{other_name} must be distinct from {name}")


def _validate_otlp_auth(operator: OperatorSettings) -> None:
    if operator.otlp_allow_unauthenticated and operator.profile != "local":
        raise ValueError(
            "UMBOD_OTLP_ALLOW_UNAUTHENTICATED is only allowed with UMBOD_PROFILE=local"
        )


def validate_operator(operator: OperatorSettings, auth_recipe: str) -> None:
    _validate_personal_connections(operator, auth_recipe)
    _validate_user_profile(operator, auth_recipe)
    _validate_distinct_ports(operator)
    if operator.profile == "production" and not operator.root_secret.strip():
        raise ValueError("UMBOD_ROOT_SECRET is required in production")
    _validate_otlp_auth(operator)
    if auth_recipe in OIDC_AUTH_RECIPES:
        _validate_oidc_recipe(operator, auth_recipe)


def resolve_local_test_subject(operator: OperatorSettings) -> str:
    try:
        claims = jwt.decode(operator.mcp_test_bearer_token, options={"verify_signature": False})
    except jwt.InvalidTokenError:
        raise ValueError("UMBOD_MCP_TEST_BEARER_TOKEN must be a JWT for Local simulation") from None

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.strip() or subject != subject.strip():
        raise ValueError("UMBOD_MCP_TEST_BEARER_TOKEN must have a nonblank sub without surrounding whitespace")
    email = claims.get("email")
    if not isinstance(email, str) or not email.strip():
        raise ValueError("UMBOD_MCP_TEST_BEARER_TOKEN must have a nonblank email claim")
    if claims.get("iss", LOCAL_SIMULATION_ISSUER) != LOCAL_SIMULATION_ISSUER:
        raise ValueError(f"UMBOD_MCP_TEST_BEARER_TOKEN must omit iss or use {LOCAL_SIMULATION_ISSUER}")
    return subject
