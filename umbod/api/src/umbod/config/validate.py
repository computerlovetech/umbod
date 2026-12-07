import jwt

from umbod.config.app import UserProfileConfig
from umbod.config.operator import OperatorSettings
from umbod.config.personal_connection_policy import resolve_personal_connections_enabled
from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER

_VALID_PROFILES = ("local", "production")
_VALID_AUTH_RECIPES = ("none", "dev", "auth0", "entra", "google")
_OIDC_AUTH_RECIPES = ("auth0", "entra", "google")


def resolve_auth_recipe(operator: OperatorSettings) -> str:
    if operator.profile not in _VALID_PROFILES:
        raise ValueError(
            f"UMBOD_PROFILE must be one of {', '.join(_VALID_PROFILES)} (got '{operator.profile}')"
        )
    auth = (
        operator.auth
        if operator.auth is not None
        else ("dev" if operator.profile == "local" else None)
    )
    if auth is None:
        raise ValueError(
            "UMBOD_AUTH must be one of auth0, entra, google when UMBOD_PROFILE is production"
        )
    if auth not in _VALID_AUTH_RECIPES:
        raise ValueError(
            f"UMBOD_AUTH must be one of {', '.join(_VALID_AUTH_RECIPES)} (got '{auth}')"
        )
    if operator.profile == "production" and auth in ("none", "dev"):
        raise ValueError(
            f"UMBOD_AUTH={auth} is not allowed when UMBOD_PROFILE is production"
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
    if auth_recipe == "dev" and (
        not namespace.startswith("test:")
        or not namespace.removeprefix("test:").strip()
    ):
        raise ValueError(
            "Development personal connections require a test: identity namespace"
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
        operator.profile != "production" or auth_recipe not in _OIDC_AUTH_RECIPES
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
    if operator.otlp_enabled and not operator.otlp_allow_unauthenticated:
        if not operator.otlp_bearer_token.strip():
            raise ValueError(
                "UMBOD_OTLP_BEARER_TOKEN is required when OTLP ingestion is enabled"
            )
        if any(character.isspace() for character in operator.otlp_bearer_token):
            raise ValueError("UMBOD_OTLP_BEARER_TOKEN must not contain whitespace")


def validate_operator(operator: OperatorSettings, auth_recipe: str) -> None:
    _validate_personal_connections(operator, auth_recipe)
    _validate_user_profile(operator, auth_recipe)
    _validate_distinct_ports(operator)
    if operator.profile == "production" and not operator.root_secret.strip():
        raise ValueError("UMBOD_ROOT_SECRET is required in production")
    _validate_otlp_auth(operator)
    if auth_recipe in _OIDC_AUTH_RECIPES:
        _validate_oidc_recipe(operator, auth_recipe)


def resolve_local_test_subject(operator: OperatorSettings) -> str:
    try:
        claims = jwt.decode(operator.mcp_test_bearer_token, options={"verify_signature": False})
    except jwt.InvalidTokenError:
        raise ValueError("UMBOD_MCP_TEST_BEARER_TOKEN must be a JWT when UMBOD_AUTH is dev") from None

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.strip() or subject != subject.strip():
        raise ValueError("UMBOD_MCP_TEST_BEARER_TOKEN must have a nonblank sub without surrounding whitespace")
    email = claims.get("email")
    if not isinstance(email, str) or not email.strip():
        raise ValueError("UMBOD_MCP_TEST_BEARER_TOKEN must have a nonblank email claim")
    if claims.get("iss", LOCAL_DEVELOPMENT_ISSUER) != LOCAL_DEVELOPMENT_ISSUER:
        raise ValueError(f"UMBOD_MCP_TEST_BEARER_TOKEN must omit iss or use {LOCAL_DEVELOPMENT_ISSUER}")
    return subject
