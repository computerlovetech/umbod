import json
import os
import subprocess
from pathlib import Path
from typing import Any, Optional


APP_ROOT = Path(__file__).parents[3]
FRONTEND_ROOT = APP_ROOT / "frontend"


def authentication_compose_configuration(
    overrides: Optional[dict[str, str]] = None, *overlays: str
) -> dict[str, Any]:
    return json.loads(render_authentication_compose(overrides or {}, *overlays))


def render_authentication_compose(overrides: dict[str, str], *overlays: str) -> str:
    environment = {
        **{key: value for key, value in os.environ.items() if not key.startswith("UMBOD_")},
        "UMBOD_OIDC_DOMAIN": "login.example.test",
        "UMBOD_OIDC_CLIENT_ID": "test-client",
        "UMBOD_OIDC_CLIENT_SECRET": "test-secret",
        "UMBOD_OIDC_AUDIENCE": "https://audience.example.test",
        "UMBOD_ROOT_SECRET": "test-root-secret",
        "UMBOD_OAUTH2_PROXY_COOKIE_SECRET": "01234567890123456789012345678901",
        "UMBOD_PUBLIC_SITE_ORIGIN": "https://umbod-admin.computerlove.tech",
        "UMBOD_PUBLIC_SITE_HOST": "umbod-admin.computerlove.tech",
        "UMBOD_OAUTH2_PROXY_SCOPE": "openid email profile permissions offline_access",
        "UMBOD_OAUTH2_PROXY_COOKIE_REFRESH": "5m",
        "UMBOD_OAUTH2_PROXY_COOKIE_EXPIRE": "8h",
        "PUBLIC_AUTH0_DOMAIN": "",
        "PUBLIC_AUTH0_CLIENT_ID": "",
        "PUBLIC_LOGOUT_RETURN_URL": "",
        **overrides,
    }
    compose_path = environment.get(
        "UMBOD_PROXY_COMPOSE_FILE", os.environ.get("UMBOD_PROXY_COMPOSE_FILE", str(APP_ROOT / "docker-compose.yml"))
    )
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            *[option for file in (compose_path, *overlays) for option in ("-f", file)],
            "--profile",
            "auth",
            "config",
            "--format",
            "json",
        ],
        cwd=APP_ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout
