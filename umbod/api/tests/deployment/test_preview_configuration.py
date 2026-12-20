import json
import os
import subprocess

import pytest

from tests.deployment.compose import FRONTEND_ROOT, authentication_compose_configuration
from umbod.config import defaults


def test_compose_preview_limit_is_shared_by_backend_and_browser(
    subtests: pytest.Subtests,
) -> None:
    key = "UMBOD_FILESYSTEM_PREVIEW_MAX_BYTES"
    configuration = authentication_compose_configuration({key: "2097152"})
    for service in ("api", "mcp", "frontend"):
        with subtests.test(service=service):
            assert configuration["services"][service]["environment"][key] == "2097152"


def test_compose_default_preview_limit_matches_backend_configuration(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "UMBOD_FILESYSTEM_PREVIEW_MAX_BYTES"
    if key in os.environ:
        monkeypatch.delenv(key)
        configuration = authentication_compose_configuration()
    else:
        configuration = json.loads(request.getfixturevalue("default_compose_json"))
    for service in ("api", "mcp", "frontend"):
        assert configuration["services"][service]["environment"][key] == str(defaults.FILESYSTEM_PREVIEW_MAX_BYTES)


@pytest.mark.parametrize("maximum_bytes", [1, 2097152, 9007199254740991])
def test_frontend_runtime_configuration_exposes_configured_numeric_preview_limit(maximum_bytes: int) -> None:
    result = subprocess.run(
        ["/bin/sh", str(FRONTEND_ROOT / "deployment" / "generate-config.sh")],
        env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "UMBOD_FILESYSTEM_PREVIEW_MAX_BYTES": str(maximum_bytes)},
        check=True, capture_output=True, text=True,
    )
    configuration = json.loads(result.stdout)
    assert configuration["filesystemPreviewMaxBytes"] == maximum_bytes
    assert type(configuration["filesystemPreviewMaxBytes"]) is int


@pytest.mark.parametrize("maximum_bytes", ["", "0", "01", "-1", "1.5", "1.0", "1e3", "true", "invalid", "9007199254740992"])
def test_frontend_startup_rejects_invalid_preview_limits(maximum_bytes: str) -> None:
    result = subprocess.run(
        ["/bin/sh", str(FRONTEND_ROOT / "deployment" / "generate-config.sh")],
        env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "UMBOD_FILESYSTEM_PREVIEW_MAX_BYTES": maximum_bytes},
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert "preview" in result.stderr.lower()
