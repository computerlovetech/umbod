import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest


RUNNER = Path(__file__).with_name("run.sh")
IMAGE_IDS = tuple(f"sha256:{character * 64}" for character in "abc")


def run_runtime(*arguments: str, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(RUNNER), *arguments],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )


@pytest.mark.parametrize(
    "arguments",
    [("--prebuilt-images", *IMAGE_IDS[:2]), ("--prebuilt-images", "umbod:ci", *IMAGE_IDS[1:])],
)
def test_prebuilt_requires_three_full_image_ids(arguments: tuple[str, ...]) -> None:
    result = run_runtime(*arguments, environment={"PATH": os.defpath})

    assert result.returncode == 2
    assert "--prebuilt-images" in result.stderr or "full sha256 image IDs" in result.stderr


@pytest.fixture
def runner_environment(tmp_path: Path) -> dict[str, str]:
    programs = tmp_path / "bin"
    programs.mkdir()
    image_tags = tmp_path / "image-tags"
    image_tags.touch()
    commands = {
        "docker": '''printf "docker %s\\n" "$*" >> "$COMMAND_LOG"
case "$1 ${2:-} ${3:-}" in
    'image inspect --format') printf "%s\\n" "$TAG_COUNT" ;;
    'image inspect '*) grep -Fxq -- "$3" "$IMAGE_TAGS" ;;
    'image tag '*)
        if [[ "$3" == "$FAIL_TAG_ID" ]]; then exit 42; fi
        printf "%s\\n" "$4" >> "$IMAGE_TAGS"
        ;;
esac''',
        "kind": 'printf "kind %s\\n" "$*" >> "$COMMAND_LOG"\n'
        'if [[ "$1" == load && "$FAIL_LOAD" == true ]]; then sleep "$LOAD_DELAY"; exit 41; fi',
        "kubectl": "true",
        "helm": 'printf "helm %s\\n" "$*" >> "$COMMAND_LOG"\n'
        'if [[ "$3" == test ]]; then exit 43; fi',
        "curl": "true",
        "uv": "true",
        "python3": 'if [[ "$*" == *CLOCK_MONOTONIC* && "$FAIL_CLOCK" == true ]]; then exit 90; fi\n'
        'exec "$HOST_PYTHON3" "$@"',
    }
    for command, script in commands.items():
        program = programs / command
        program.write_text(f"#!/bin/bash\n{script}\n")
        program.chmod(0o755)
    return {
        "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "COMMAND_LOG": str(tmp_path / "commands"),
        "TAG_COUNT": "1",
        "IMAGE_TAGS": str(image_tags),
        "FAIL_TAG_ID": "",
        "FAIL_LOAD": "true",
        "LOAD_DELAY": "0",
        "HOST_PYTHON3": shutil.which("python3") or sys.executable,
        "FAIL_CLOCK": "false",
        "UMBOD_TEST_KIND_CLUSTER_NAME": "umbod-runtime-unit-test",
    }


def test_conflicting_readiness_profiles_fail_before_cluster_creation(runner_environment: dict[str, str]) -> None:
    result = run_runtime("--fast-readiness", "--standard-readiness", environment=runner_environment)

    assert result.returncode == 2
    assert not Path(runner_environment["COMMAND_LOG"]).exists()


def test_source_mode_builds_and_loads_all_three_images(runner_environment: dict[str, str]) -> None:
    result = run_runtime(environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 41
    builds = [command for command in commands if command.startswith("docker build --tag ")]
    tags = [command.split()[3] for command in builds]
    assert len(set(tags)) == 3
    assert f"kind load docker-image --name umbod-runtime-unit-test {' '.join(tags)}" in commands
    assert "kind delete cluster --name umbod-runtime-unit-test" in commands


@pytest.mark.parametrize(
    "probe_options,fast_readiness",
    [((), True), (("--fast-readiness",), True), (("--standard-readiness",), False)],
)
def test_prebuilt_mode_installs_and_cleans_up_only_run_tags(
    runner_environment: dict[str, str], probe_options: tuple[str, ...], fast_readiness: bool,
) -> None:
    runner_environment["FAIL_LOAD"] = "false"
    result = run_runtime("--prebuilt-images", *IMAGE_IDS, *probe_options, environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 43
    assert not any(command.startswith("docker build ") for command in commands)
    retags = [command.split()[3:] for command in commands if command.startswith("docker image tag ")]
    assert [image_id for image_id, _ in retags] == list(IMAGE_IDS)
    aliases = [alias for _, alias in retags]
    assert all(":kind-run-" in alias for alias in aliases)
    load = f"kind load docker-image --name umbod-runtime-unit-test {' '.join(aliases)}"
    install = next(command for command in commands if " install umbod " in command)
    test = next(command for command in commands if " test umbod " in command)
    assert commands.index(load) < commands.index(install) < commands.index(test)
    tag_overrides = ",".join(
        f"{component}.image.tag={alias.rsplit(':', 1)[1]}"
        for component, alias in zip(("core", "frontend", "plugins"), aliases, strict=True)
    )
    assert f"--set-string {tag_overrides}" in install
    assert ("--set readinessProbe.initialDelaySeconds=0,readinessProbe.periodSeconds=2" in install) == fast_readiness
    assert [command for command in commands if command.startswith("docker image rm ")] == [
        f"docker image rm {alias}" for alias in aliases
    ]
    assert "kind delete cluster --name umbod-runtime-unit-test" in commands


def test_failed_image_import_reports_failed_phase_and_successful_cleanup(runner_environment: dict[str, str]) -> None:
    runner_environment["LOAD_DELAY"] = "0.1"

    result = run_runtime(environment=runner_environment)

    records = re.findall(r"^Kind runtime timing: phase=(\w+) wall_seconds=(\d+\.\d{3}) exit_status=(\d+)$", result.stderr, re.MULTILINE)
    assert result.returncode == 41
    assert [(phase, status) for phase, _, status in records] == [
        ("preflight", "0"),
        ("image_preparation", "0"),
        ("kind_create", "0"),
        ("image_import", "41"),
        ("teardown", "0"),
        ("total", "41"),
    ]
    elapsed = {phase: float(seconds) for phase, seconds, _ in records}
    assert elapsed["total"] >= elapsed["image_import"] >= 0.1


def test_clock_failure_preserves_cleanup_and_original_status(runner_environment: dict[str, str]) -> None:
    runner_environment["FAIL_CLOCK"] = "true"

    result = run_runtime(environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 41
    assert "phase=image_import wall_seconds=unavailable exit_status=41" in result.stderr
    assert "phase=teardown wall_seconds=unavailable exit_status=0" in result.stderr
    assert "kind delete cluster --name umbod-runtime-unit-test" in commands


def test_invalid_backend_is_reported_as_a_preflight_failure(runner_environment: dict[str, str]) -> None:
    runner_environment["UMBOD_TEST_CONTENT_BACKEND"] = "invalid"

    result = run_runtime(environment=runner_environment)

    assert result.returncode == 1
    assert re.search(r"phase=preflight wall_seconds=\d+\.\d{3} exit_status=1", result.stderr)
    assert not Path(runner_environment["COMMAND_LOG"]).exists()


def test_partial_tagging_failure_removes_tags_already_created(runner_environment: dict[str, str]) -> None:
    runner_environment["FAIL_TAG_ID"] = IMAGE_IDS[1]

    result = run_runtime("--prebuilt-images", *IMAGE_IDS, environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()
    created_alias = Path(runner_environment["IMAGE_TAGS"]).read_text().strip()

    assert result.returncode == 42
    assert created_alias.startswith("ghcr.io/computerlovetech/umbod:kind-run-")
    assert [command for command in commands if command.startswith("docker image rm ")] == [
        f"docker image rm {created_alias}"
    ]
    assert not any(command.startswith("kind create cluster ") for command in commands)


def test_untagged_image_is_rejected_before_kind_creation(runner_environment: dict[str, str]) -> None:
    runner_environment["TAG_COUNT"] = "0"

    result = run_runtime("--prebuilt-images", *IMAGE_IDS, environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 1
    assert "must exist locally with at least one tag" in result.stderr
    assert not any(command.startswith(("kind ", "docker image tag ")) for command in commands)
