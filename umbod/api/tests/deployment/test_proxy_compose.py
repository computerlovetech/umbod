import json
import os
import re
import subprocess
from typing import Any

import pytest

from tests.deployment.compose import APP_ROOT, authentication_compose_configuration


@pytest.fixture
def configuration(default_compose_json: str) -> dict[str, Any]:
    return json.loads(default_compose_json)


def test_local_api_and_mcp_receive_the_same_simulation_settings() -> None:
    simulation = {
        "UMBOD_ADMIN_AUTHENTICATION_SIMULATED_ADMIN": "false",
        "UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_EMAIL": "local-admin@example.test",
        "UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_NAME": "Local admin",
    }
    configuration = authentication_compose_configuration(simulation)
    for service in ("api", "mcp"):
        environment = configuration["services"][service]["environment"]
        assert {name: environment[name] for name in simulation} == simulation


@pytest.mark.parametrize(
    ("hosting", "overlays", "ports"),
    [
        ("separate", (), {8011, 8013}),
        ("shared", ("docker-compose.mcp-shared.yml",), {8011}),
    ],
)
def test_local_compose_limits_simulated_services_to_loopback(
    hosting: str, overlays: tuple[str, ...], ports: set[int],
) -> None:
    services = authentication_compose_configuration(
        {"UMBOD_PROXY_COMPOSE_FILE": "docker-compose.yml"}, *overlays
    )["services"]
    for service in services.values():
        assert service["labels"]["traefik.enable"] == "false"
        assert {port["host_ip"] for port in service["ports"]} == {"127.0.0.1"}
    assert {port["target"] for port in services["mcp"]["ports"]} == ports
    for name in ("api", "mcp"):
        environment = services[name]["environment"]
        assert environment.get("UMBOD_AUTH") is None
        assert environment["UMBOD_PROFILE"] == "local"
        assert environment["UMBOD_DEPLOYMENT_MODE"] == "standalone"
        assert environment["UMBOD_MCP_ADMINISTRATOR_HOSTING"] == hosting


@pytest.mark.parametrize("setting", ["UMBOD_PROFILE", "UMBOD_AUTH"])
def test_compose_preserves_blank_identity_inputs_for_operator_validation(setting: str) -> None:
    services = authentication_compose_configuration({setting: ""})["services"]
    for name in ("api", "mcp"):
        assert services[name]["environment"][setting] == ""


def test_production_compose_preserves_explicit_provider_and_gateway() -> None:
    services = authentication_compose_configuration({
        "UMBOD_PROFILE": "production",
        "UMBOD_AUTH": "auth0",
        "UMBOD_TRAEFIK_ENABLED": "true",
        "UMBOD_PUBLISH_ADDRESS": "192.0.2.1",
    })["services"]
    for service in services.values():
        assert service["labels"]["traefik.enable"] == "true"
    for name in ("api", "mcp"):
        environment = services[name]["environment"]
        assert environment["UMBOD_PROFILE"] == "production"
        assert environment["UMBOD_AUTH"] == "auth0"
        assert environment["UMBOD_OIDC_CLIENT_SECRET"] == "test-secret"
        assert {port["host_ip"] for port in services[name]["ports"]} == {"192.0.2.1", "127.0.0.1"}


def test_admin_authentication_headers_are_aligned_across_services(configuration: dict[str, Any]) -> None:
    services = configuration["services"]
    proxy_labels = services["oauth2-proxy"]["labels"]
    api_header = services["api"]["environment"]["UMBOD_ADMIN_JWT_HEADER"]
    forwarded_headers = {
        header.strip().lower()
        for header in proxy_labels[
            "traefik.http.middlewares.umbod-auth.forwardauth.authResponseHeaders"
        ].split(",")
    }
    assert api_header.lower() in forwarded_headers
    assert proxy_labels["traefik.http.middlewares.umbod-auth.forwardauth.address"] == (
        "http://oauth2-proxy:4180/oauth2/auth"
    )
    alpha = configuration["configs"]["oauth2-proxy-alpha"]["content"]
    assert "name: X-Auth-Request-Access-Token" in alpha
    assert (
        "name: Authorization\n    values: [{claim: access_token, prefix: 'Bearer '}]"
        in alpha
    )
    assert "name: X-Auth-Request-ID-Token\n    values: [{claim: id_token}]" in alpha
    assert "x-auth-request-id-token" in forwarded_headers
    assert services["api"]["environment"]["UMBOD_USER_PROFILE_MODE"] == "access_claims"


def test_browser_pages_use_gateway_upstream_without_error_middleware(configuration: dict[str, Any]) -> None:
    services = configuration["services"]
    frontend_labels = services["frontend"]["labels"]
    for router in ("umbod-frontend", "umbod-frontend-secure"):
        prefix = f"traefik.http.routers.{router}"
        if f"{prefix}.rule" in frontend_labels:
            assert frontend_labels[f"{prefix}.service"] == "umbod-oauth"
    assert not any(
        "umbod-auth-errors" in label
        for service in services.values()
        for label in service.get("labels", {})
    )
    alpha = configuration["configs"]["oauth2-proxy-alpha"]["content"]
    assert "BindAddress: 0.0.0.0:4180" in alpha
    assert "uri: http://frontend:3000/" in alpha
    assert "static://" not in alpha


def test_browser_api_uses_authenticated_python_router_without_html_redirect(configuration: dict[str, Any]) -> None:
    services = configuration["services"]
    api_labels = services["api"]["labels"]
    for router in ("umbod-browser-api", "umbod-browser-api-secure"):
        prefix = f"traefik.http.routers.{router}"
        if f"{prefix}.rule" in api_labels:
            assert api_labels[f"{prefix}.rule"].replace("$$", "$") == (
                "Host(`umbod-admin.computerlove.tech`) && PathPrefix(`/api/`)"
                " && !PathRegexp(`^/api/install/v1/(codex|claude-code)/telemetry/redeem/?$`)"
            )
            assert api_labels[f"{prefix}.middlewares"].split(",") in [
                ["umbod-browser-response@docker", "umbod-auth@docker"],
                [
                    "umbod-admin-forwarded-https@docker",
                    "umbod-browser-response@docker",
                    "umbod-auth@docker",
                ],
            ]
            assert api_labels[f"{prefix}.service"] == "umbod-browser-api"
            assert api_labels[f"{prefix}.priority"] == "50"
    assert (
        api_labels["traefik.http.services.umbod-browser-api.loadbalancer.server.port"]
        == "8000"
    )
    assert not any("stripprefix" in label.lower() for label in api_labels)


def test_public_signed_out_and_favicon_routes_bypass_authentication(configuration: dict[str, Any]) -> None:
    services = configuration["services"]
    labels = services["frontend"]["labels"]
    for router in ("umbod-signed-out", "umbod-signed-out-secure"):
        prefix = f"traefik.http.routers.{router}"
        assert labels[f"{prefix}.rule"] == (
            "Host(`umbod-admin.computerlove.tech`) && Path(`/signed-out.html`)"
        )
        assert labels[f"{prefix}.service"] == "umbod-frontend"
        assert labels[f"{prefix}.priority"] == "20"
        assert f"{prefix}.middlewares" not in labels
    for router in ("umbod-favicon", "umbod-favicon-secure"):
        prefix = f"traefik.http.routers.{router}"
        if f"{prefix}.rule" in labels:
            assert labels[f"{prefix}.service"] == "umbod-frontend"
            assert f"{prefix}.middlewares" not in labels
    oauth_labels = services["oauth2-proxy"]["labels"]
    assert oauth_labels["traefik.http.routers.umbod-oauth.priority"] == "100"
    assert oauth_labels["traefik.http.routers.umbod-oauth.service"] == "umbod-oauth"


def test_static_frontend_receives_only_public_configuration_and_proxy_target() -> None:
    frontend = authentication_compose_configuration(
        {
            "PUBLIC_AUTH0_DOMAIN": "login.example.test",
            "PUBLIC_AUTH0_CLIENT_ID": "test-client",
            "PUBLIC_LOGOUT_RETURN_URL": "https://umbod-admin.computerlove.tech/signed-out.html",
        }
    )["services"]["frontend"]
    environment = frontend["environment"]
    assert environment["PUBLIC_AUTH0_DOMAIN"] == "login.example.test"
    assert environment["PUBLIC_AUTH0_CLIENT_ID"] == "test-client"
    assert (
        environment["PUBLIC_LOGOUT_RETURN_URL"]
        == "https://umbod-admin.computerlove.tech/signed-out.html"
    )
    assert environment["PUBLIC_API_BASE_URL"] == "/api"
    assert set(environment).issubset(
        {
            "PUBLIC_API_BASE_URL",
            "PUBLIC_MCP_BASE_URL",
            "API_PROXY_ORIGIN",
            "UMBOD_FILESYSTEM_PREVIEW_MAX_BYTES",
            "PUBLIC_AUTH0_DOMAIN",
            "PUBLIC_AUTH0_CLIENT_ID",
            "PUBLIC_LOGOUT_RETURN_URL",
        }
    )
    assert "node" not in " ".join(frontend["healthcheck"]["test"])


def test_default_local_logout_configuration_is_null(request: pytest.FixtureRequest) -> None:
    base_file = str(APP_ROOT / "docker-compose.yml")
    if os.environ.get("UMBOD_PROXY_COMPOSE_FILE", base_file) == base_file:
        configuration = request.getfixturevalue("configuration")
    else:
        configuration = authentication_compose_configuration({"UMBOD_PROXY_COMPOSE_FILE": base_file})
    environment = configuration["services"]["frontend"]["environment"]
    assert {
        environment[name]
        for name in (
            "PUBLIC_AUTH0_DOMAIN",
            "PUBLIC_AUTH0_CLIENT_ID",
            "PUBLIC_LOGOUT_RETURN_URL",
        )
    } == {""}
    generated = subprocess.run(
        ["sh", str(APP_ROOT / "frontend/deployment/generate-config.sh")],
        env={**os.environ, **environment},
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(generated.stdout)["logout"] is None


def test_browser_response_stripping_does_not_change_internal_forwardauth(configuration: dict[str, Any]) -> None:
    services = configuration["services"]
    frontend_labels = services["frontend"]["labels"]
    stripping_prefix = (
        "traefik.http.middlewares.umbod-browser-response.headers.customresponseheaders"
    )
    headers = {
        "Authorization",
        "X-Auth-Request-Access-Token",
        "X-Auth-Request-ID-Token",
        "X-Auth-Request-User",
        "X-Auth-Request-Email",
        "X-Auth-Request-Preferred-Username",
        "X-Auth-Request-Groups",
        "X-Forwarded-Access-Token",
    }
    assert all(
        frontend_labels[f"{stripping_prefix}.{header}"] == "" for header in headers
    )
    for router in ("umbod-frontend", "umbod-frontend-secure"):
        assert frontend_labels[f"traefik.http.routers.{router}.middlewares"].split(
            ","
        ) in [
            ["umbod-browser-response@docker"],
            ["umbod-admin-forwarded-https@docker", "umbod-browser-response@docker"],
        ]
    for service in services.values():
        for label, value in service.get("labels", {}).items():
            if (
                label.endswith(".middlewares")
                and "umbod-browser-response@docker" in value
            ):
                assert label in {
                    "traefik.http.routers.umbod-frontend.middlewares",
                    "traefik.http.routers.umbod-frontend-secure.middlewares",
                    "traefik.http.routers.umbod-browser-api.middlewares",
                    "traefik.http.routers.umbod-browser-api-secure.middlewares",
                    "traefik.http.routers.umbod-upload-transfer.middlewares",
                    "traefik.http.routers.umbod-install.middlewares",
                    "traefik.http.routers.umbod-install-secure.middlewares",
                    "traefik.http.routers.umbod-oauth.middlewares",
                    "traefik.http.routers.umbod-oauth-secure.middlewares",
                }
    for router in ("umbod-install", "umbod-install-secure"):
        assert frontend_labels[f"traefik.http.routers.{router}.middlewares"].split(
            ","
        ) == ["umbod-browser-response@docker"]
    oauth_labels = services["oauth2-proxy"]["labels"]
    for router in ("umbod-oauth", "umbod-oauth-secure"):
        prefix = f"traefik.http.routers.{router}"
        if f"{prefix}.rule" in oauth_labels:
            middleware = oauth_labels[f"{prefix}.middlewares"].split(",")
            assert "umbod-browser-response@docker" in middleware
            assert "umbod-auth@docker" not in middleware
    assert "X-Auth-Request-Access-Token" in oauth_labels[
        "traefik.http.middlewares.umbod-auth.forwardauth.authResponseHeaders"
    ].split(",")


def test_browser_zip_routes_match_only_named_archives_in_the_public_router(configuration: dict[str, Any]) -> None:
    labels = configuration["services"]["frontend"]["labels"]
    for router in ("umbod-install", "umbod-install-secure"):
        rule = labels[f"traefik.http.routers.{router}.rule"]
        assert "(Method(`GET`) || Method(`HEAD`)) && PathRegexp" in rule
        downloads = re.findall(r"PathRegexp\(`([^`]+)`\)", rule)[0]
        assert re.search(downloads, "/api/install/v1/browser/claude/plugin.zip") is not None
        assert re.search(downloads, "/api/install/v1/browser/chatgpt/skill.zip") is not None
        assert re.search(downloads, "/api/install/v1/browser/claude/plugin.zip/other") is None
        assert re.search(downloads, "/api/install/v1/browser/chatgpt/plugin.zip") is None


def test_alpha_provider_fixes_audience_and_does_not_mix_legacy_flags(configuration: dict[str, Any]) -> None:
    proxy = configuration["services"]["oauth2-proxy"]
    command = proxy["command"]
    alpha = configuration["configs"]["oauth2-proxy-alpha"]["content"]
    assert "--alpha-config=/etc/oauth2-proxy/alpha.yml" in command
    assert {
        "source": "oauth2-proxy-alpha",
        "target": "/etc/oauth2-proxy/alpha.yml",
    }.items() <= proxy["configs"][0].items()
    assert "audienceClaims: [aud]" in alpha
    assert "emailClaim: email" in alpha
    assert "issuerURL: https://login.example.test/" in alpha
    assert "clientID:" in alpha and "test-client" in alpha
    assert "${UMBOD_OIDC_CLIENT_SECRET}" in alpha
    assert "test-secret" not in alpha
    assert proxy["environment"]["UMBOD_OIDC_CLIENT_SECRET"] == "test-secret"
    assert 'name: audience\n        default: ["https://audience.example.test"]' in alpha
    assert "allow:" not in alpha
    forbidden = (
        "--http-address=",
        "--provider=",
        "--oidc-",
        "--client-",
        "--scope=",
        "--login-url=",
        "--upstream=",
        "--pass-access-token=",
        "--set-xauthrequest=",
        "--set-authorization-header=",
        "--pass-authorization-header=",
        "--auth-request-extra-params=",
    )
    assert not any(option.startswith(forbidden) for option in command)
    assert {
        option for option in command if option.startswith("--whitelist-domain=")
    } == {
        "--whitelist-domain=login.example.test",
        "--whitelist-domain=umbod-admin.computerlove.tech",
    }
    assert "--cookie-refresh=5m" in command
    assert "--cookie-expire=8h" in command
    assert "offline_access" in alpha


def test_https_gateway_contract_preserves_secure_csrf_cookie_configuration(configuration: dict[str, Any]) -> None:
    services = configuration["services"]
    proxy = services["oauth2-proxy"]
    labels = proxy["labels"]
    prefix = "traefik.http.middlewares.umbod-admin-forwarded-https.headers.customrequestheaders"
    if f"{prefix}.X-Forwarded-Proto" not in labels:
        return
    assert labels[f"{prefix}.X-Forwarded-Proto"] == "https"
    assert labels[f"{prefix}.X-Forwarded-Port"] == "443"
    assert {
        "--cookie-secure=true",
        "--cookie-httponly=true",
        "--cookie-samesite=lax",
        "--cookie-path=/",
    }.issubset(proxy["command"])
    for service, routers in (
        ("oauth2-proxy", ("umbod-oauth", "umbod-oauth-secure")),
        ("frontend", ("umbod-frontend", "umbod-frontend-secure")),
        ("api", ("umbod-browser-api", "umbod-browser-api-secure")),
    ):
        for router in routers:
            middleware = services[service]["labels"][
                f"traefik.http.routers.{router}.middlewares"
            ].split(",")
            assert middleware[0] == "umbod-admin-forwarded-https@docker"
