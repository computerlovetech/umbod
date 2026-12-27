import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).with_name("select_tests.py")
API = SCRIPT.parents[2] / "api"


def select(*args: str, cwd: Path = API) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, SCRIPT, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (
            ["--test", "connectors/sdk/test_tools.py"],
            ["signed_identity", "deferred", "codemode"],
        ),
        (["--feature", "authentication/"], ["development", "unmapped_identity", "signed_identity"]),
        (
            ["--test", "authentication/test_identity_directory.py::test_signed_identity_observation_and_admin_directory"],
            ["signed_identity"],
        ),
        (["--feature", "personal", "--stage", "signed_identity"], ["signed_identity"]),
        (["--stage", "deferred"], ["deferred"]),
        (["--test", "connectors/sdk/test_installed.py"], ["installed"]),
        (["--test", "connectors/sdk/test_mixed.py"], ["installed"]),
        (["--feature", "connectors/sdk"], ["unmapped_identity", "signed_identity", "deferred", "codemode", "installed"]),
    ],
)
def test_stdout_contains_only_unique_matching_stages_in_runner_order(
    arguments: list[str], expected: list[str]
) -> None:
    result = select(*arguments)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--feature", "."],
        ["--feature", "../live_runtime_tests/personal"],
        ["--feature", str(API / "live_runtime_tests/personal")],
        ["--feature", "personal/test_mcp_execution.py"],
        ["--test", "personal"],
        ["--test", "personal/test_mcp_execution.py::"],
        ["--test", "personal/test_mcp_execution.py::test_missing"],
        ["--test", "personal/test_mcp_execution.py", "--stage", "development"],
        ["--stage", "live_signed_identity"],
        ["--feature", "personal", "--test", "personal/test_mcp_execution.py"],
    ],
)
def test_invalid_or_empty_selection_reports_only_to_stderr(arguments: list[str]) -> None:
    result = select(*arguments)
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr


def test_feature_symlink_cannot_escape_suite(tmp_path: Path) -> None:
    suite = tmp_path / "live_runtime_tests"
    suite.mkdir()
    (suite / "outside").symlink_to(tmp_path, target_is_directory=True)
    result = select("--feature", "outside", cwd=tmp_path)
    assert result.returncode != 0
    assert "relative path inside live_runtime_tests" in result.stderr
    assert result.stdout == ""
