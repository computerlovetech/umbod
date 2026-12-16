import os
import subprocess
from pathlib import Path

import pytest

RUNNER = Path(__file__).with_name("run.sh")

DOCKER = """
case "$1 ${2:-}" in
    "info --format") echo "${DAEMON_ID:-local}" ;;
    "ps -aq")
        if [[ -f "$HOME/node" && "$*" == *"cluster=custom-name" ]]; then
            printf '%064d\\n' 1
        fi ;;
    "container inspect") head -1 "$HOME/node" ;;
    "container rm")
        [[ "$4" == "$(printf '%064d' 1)" ]] || exit 74
        if [[ "$PARTIAL" != true ]]; then rm "$HOME/node"; fi ;;
esac
"""

KIND = """
case "$1" in
    get) if [[ -f "$HOME/node" ]]; then printf 'custom-name\\n'; fi ;;
    create)
        if [[ "$UMBOD_TEST_KIND_KEEP_CLUSTER" == true ]]; then
            printf 'unmarked\\n' > "$HOME/node"
        else
            python3 -c '
import json
import sys
from pathlib import Path
mount = json.loads(Path(sys.argv[1]).read_text())["nodes"][0]["extraMounts"][0]
assert Path(mount["hostPath"]).is_dir()
assert mount["readOnly"]
sys.stdout.write(mount["containerPath"])
' "${!#}" > "$HOME/node" || exit 71
        fi
        exit "$CREATE_STATUS" ;;
    load) exit 41 ;;
    delete)
        if [[ "$FAIL_DELETE" == true ]]; then exit 75; fi
        rm "$HOME/node" ;;
esac
"""


@pytest.fixture
def environment(tmp_path: Path) -> dict[str, str]:
    programs = tmp_path / "bin"
    programs.mkdir()
    for name in ("docker", "kind", "kubectl", "helm", "curl", "uv"):
        program = programs / name
        program.write_text("#!/bin/bash\n" + {"docker": DOCKER, "kind": KIND}.get(name, "true"))
        program.chmod(0o755)
    return {
        "HOME": str(tmp_path),
        "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
        "UMBOD_TEST_KIND_CLUSTER_NAME": "custom-name",
        "CREATE_STATUS": "0",
    }


def run(environment: dict[str, str], **options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(RUNNER)],
        env=environment | options,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def test_abandoned_cluster_is_retried_until_removal_is_verified(
    environment: dict[str, str], tmp_path: Path,
) -> None:
    node = tmp_path / "node"
    first = run(environment, FAIL_DELETE="true")
    assert first.returncode == 41
    assert "Failed to clean up Kind cluster" in first.stderr
    assert node.read_text().startswith("/umbod-runtime-")

    partial = run(environment, PARTIAL="true")
    assert partial.returncode == 1
    assert "Failed to recover Kind registration" in partial.stderr

    retry = run(environment)
    assert retry.returncode == 41
    assert "Cleaning abandoned Kind cluster: custom-name" in retry.stderr
    assert not node.exists()


def test_switching_daemons_keeps_the_original_registration(environment: dict[str, str], tmp_path: Path) -> None:
    assert run(environment, FAIL_DELETE="true").returncode == 41
    node = tmp_path / "node"
    original = node.read_text()
    node.unlink()

    assert run(environment, DAEMON_ID="other").returncode == 41
    node.write_text(original)
    result = run(environment)

    assert "Cleaning abandoned Kind cluster: custom-name" in result.stderr
    assert not node.exists()


def test_reused_name_does_not_transfer_ownership(environment: dict[str, str], tmp_path: Path) -> None:
    assert run(environment, FAIL_DELETE="true").returncode == 41
    node = tmp_path / "node"
    node.write_text("/umbod-runtime-" + "0" * 32)

    result = run(environment)

    assert "Kind cluster already exists: custom-name" in result.stderr
    assert node.exists()


def test_retention_survives_next_run(environment: dict[str, str], tmp_path: Path) -> None:
    assert run(environment, UMBOD_TEST_KIND_KEEP_CLUSTER="true").returncode == 41

    result = run(environment)

    assert "Kind cluster already exists: custom-name" in result.stderr
    assert (tmp_path / "node").read_text().strip() == "unmarked"


def test_failed_create_removes_partially_created_node(environment: dict[str, str], tmp_path: Path) -> None:
    result = run(environment, CREATE_STATUS="44")

    assert result.returncode == 44
    assert not (tmp_path / "node").exists()
