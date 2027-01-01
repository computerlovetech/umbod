import json
import os
import subprocess
from typing import Any

import pytest

from tests.deployment.paths import APP_ROOT


def render_compose(environment: dict[str, str], *options: str) -> dict[str, Any]:
    result = subprocess.run(
        ["docker", "compose", "--env-file", os.devnull, *options, "config", "--format", "json"],
        cwd=APP_ROOT,
        env={"HOME": os.environ["HOME"], "PATH": os.environ["PATH"], **environment},
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def local_compose() -> dict[str, Any]:
    return render_compose({})


def test_checkout_build_uses_only_the_bundled_local_launcher(local_compose: dict[str, Any]) -> None:
    assert local_compose["name"] == "umbod-local-dev"
    assert set(local_compose["services"]) == {"umbod"}
    service = local_compose["services"]["umbod"]
    assert service["build"] == {"context": str(APP_ROOT.parent), "dockerfile": "umbod/api/Dockerfile"}
    assert service.get("command") is None
    assert service.get("entrypoint") is None
    assert service["stop_grace_period"] == "30s"
    assert set(service) <= {"build", "command", "entrypoint", "networks", "ports", "stop_grace_period", "volumes"}


def test_only_workspace_and_shared_mcp_are_published_on_loopback(local_compose: dict[str, Any]) -> None:
    service = local_compose["services"]["umbod"]
    assert set(service["networks"]) == {"default"}
    assert not local_compose["networks"]["default"].get("external")
    assert sorted(
        (port["host_ip"], port["published"], port["target"], port["protocol"]) for port in service["ports"]
    ) == [("127.0.0.1", "8000", 8000, "tcp"), ("127.0.0.1", "8011", 8011, "tcp")]


def test_local_state_is_writable_and_scoped_to_the_project(local_compose: dict[str, Any]) -> None:
    mount, = local_compose["services"]["umbod"]["volumes"]
    assert (mount["type"], mount["source"], mount["target"]) == ("volume", "local-data", "/data")
    assert not mount.get("read_only")
    assert local_compose["volumes"] == {"local-data": {"name": "umbod-local-dev_local-data"}}
    isolated = render_compose({}, "--project-name", "isolated-checkout")
    assert isolated["volumes"]["local-data"]["name"] == "isolated-checkout_local-data"


def test_legacy_settings_and_optional_profiles_cannot_change_local_compose(local_compose: dict[str, Any]) -> None:
    legacy = {
        "UMBOD_PROFILE": "production",
        "UMBOD_DEPLOYMENT_MODE": "cluster",
        "UMBOD_AUTH": "oidc",
        "UMBOD_ROOT_SECRET": "unused-test-value",
        "UMBOD_CONNECTOR_STORE": "postgresql",
        "UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN": "postgresql://db.invalid/legacy",
        "UMBOD_FILESYSTEM_CONTENT_BACKEND": "s3",
        "UMBOD_CORE_IMAGE": "legacy:latest",
        "UMBOD_TRAEFIK_ENABLED": "true",
        "UMBOD_PUBLISH_ADDRESS": "0.0.0.0",
    }
    assert render_compose(legacy, "--profile", "*") == local_compose
