from pathlib import Path

import jwt
import pytest
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleProvider

from umbod.config import AppConfig, load_app_config_without_env_file
from umbod.config.identity_policy import local_simulation_identity_enabled
from umbod.core.callers import LOCAL_SIMULATION_ISSUER
from umbod.mcp.auth.factory import MCPAuthProviderFactory
from umbod.rest.authentication import JwtVerificationError
from umbod.rest.authentication.middleware import JwtVerifierFactory


@pytest.mark.asyncio
@pytest.mark.parametrize("simulated_admin", [False, True])
async def test_local_mcp_uses_rest_identity_but_preserves_only_public_test_groups(
    monkeypatch: pytest.MonkeyPatch, simulated_admin: bool,
) -> None:
    token = jwt.encode({
        "sub": "shared-author", "email": "raw@example.com", "name": "Raw Name",
        "roles": ["configured-admins", "engineering"], "idtyp": "app",
    }, "", algorithm="none")
    monkeypatch.setenv("UMBOD_PROFILE", "local")
    monkeypatch.delenv("UMBOD_AUTH", raising=False)
    monkeypatch.setenv("UMBOD_MCP_TEST_BEARER_TOKEN", token)
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_ADMIN", str(simulated_admin))
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_NAME", "Configured Name")
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_EMAIL", "configured@example.com")
    monkeypatch.setenv("UMBOD_ADMIN_GROUP", "configured-admins")
    monkeypatch.setenv("UMBOD_ADMIN_MEMBERSHIP_CLAIM", "roles")
    monkeypatch.setenv("UMBOD_MCP_PERMISSION_CLAIM", "roles")
    monkeypatch.setenv("UMBOD_PUBLIC_MCP_ORIGIN", "http://localhost:8112")
    monkeypatch.setenv("UMBOD_MCP_ADMINISTRATOR_BASE_URL", "http://localhost:8113")
    settings = load_app_config_without_env_file()

    factory = MCPAuthProviderFactory()
    public = factory.create(settings)
    administrator = factory.create_for_base_url(settings, settings.mcp_administrator.base_url)
    assert public is not None and administrator is not None
    assert str(public.base_url) == "http://localhost:8112/"
    assert str(administrator.base_url) == "http://localhost:8113/"
    assert await public.verify_token(f"{token}x") is None
    assert await administrator.verify_token(f"{token}x") is None

    rest_claims = JwtVerifierFactory().create(settings).verify(token).claims
    assert rest_claims == {
        "sub": "shared-author", "iss": LOCAL_SIMULATION_ISSUER,
        "email": "configured@example.com", "name": "Configured Name",
        **({"roles": ["configured-admins"]} if simulated_admin else {}),
    }
    administrator_token = await administrator.verify_token(token)
    public_token = await public.verify_token(token)
    assert isinstance(administrator_token, AccessToken)
    assert isinstance(public_token, AccessToken)
    assert administrator_token.claims == rest_claims
    groups = ["configured-admins", "engineering"] if simulated_admin else ["engineering"]
    assert public_token.claims == {**rest_claims, "roles": groups}


@pytest.mark.parametrize("profile,auth_recipe", [("local", "none"), ("local", "google"), ("production", "google")])
def test_explicit_operator_recipes_ignore_test_identity_flags(
    monkeypatch: pytest.MonkeyPatch, profile: str, auth_recipe: str, tmp_path: Path,
) -> None:
    monkeypatch.setenv("UMBOD_PROFILE", profile)
    monkeypatch.setenv("UMBOD_AUTH", auth_recipe)
    monkeypatch.setenv("UMBOD_MCP_TEST_BEARER_TOKEN", "deliberately-invalid")
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_ADMIN", "true")
    monkeypatch.setenv("UMBOD_OIDC_CLIENT_ID", "provider-client")
    monkeypatch.setenv("UMBOD_OIDC_AUDIENCE", "provider-client")
    monkeypatch.setenv("UMBOD_OIDC_ISSUER_URL", "https://accounts.google.com")
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "test-root-secret")
    monkeypatch.setenv("UMBOD_OAUTH_STORAGE_DIRECTORY", str(tmp_path))
    settings = load_app_config_without_env_file()

    factory = MCPAuthProviderFactory()
    providers = (factory.create(settings), factory.create_for_base_url(settings, settings.mcp_administrator.base_url))
    assert all(isinstance(provider, GoogleProvider) if auth_recipe == "google" else provider is None for provider in providers)
    assert not local_simulation_identity_enabled(settings)
    assert settings.mcp.test_bearer_token == ""
    verifier = JwtVerifierFactory().create(settings)
    with pytest.raises(JwtVerificationError):
        verifier.verify(AppConfig().mcp.test_bearer_token)
    with pytest.raises(JwtVerificationError):
        verifier.verify('{"signature":"trusted","claims":{"sub":"attacker","groups":["umbod-admins"]}}')


@pytest.mark.parametrize("profile,auth_recipe", [("production", "simulation"), ("local", "none"), ("local", "google")])
def test_runtime_recipe_rejects_simulation_even_with_forced_legacy_modes(profile: str, auth_recipe: str) -> None:
    local = AppConfig()
    settings = local.model_copy(update={
        "runtime": local.runtime.model_copy(update={"profile": profile, "auth": auth_recipe}),
    })

    factory = MCPAuthProviderFactory()
    with pytest.raises(ValueError, match="test authentication requires"):
        factory.create(settings)
    with pytest.raises(ValueError, match="test authentication requires"):
        factory.create_for_base_url(settings, settings.mcp_administrator.base_url)
    assert not local_simulation_identity_enabled(settings)
    with pytest.raises(JwtVerificationError):
        JwtVerifierFactory().create(settings).verify(settings.mcp.test_bearer_token)


def test_mcp_settings_load_permission_claim_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_MCP_PERMISSION_CLAIM", "roles")

    settings = load_app_config_without_env_file()

    assert settings.mcp.permission_group_claim == "roles"
