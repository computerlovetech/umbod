import json
import subprocess

import pytest

from tests.deployment.paths import FRONTEND_ROOT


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
