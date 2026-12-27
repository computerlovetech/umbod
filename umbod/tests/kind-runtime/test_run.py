import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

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
    'info --format '*) printf 'amd64' ;;
    'pull '*)
        for attempt in {1..100}; do
            if [[ -f "$HOME/creating" ]]; then break; fi
            sleep 0.02
        done
        [[ -f "$HOME/creating" ]] || exit 91
        touch "$HOME/pulling"
        if [[ "$CANCEL" == true ]]; then
            printf '%s' "$$" > "$HOME/docker-pid"
            kill -TERM "$PPID"
            exec sleep 10
        fi
        ;;
    'run --rm --network') if [[ "$FAIL_VALIDATION" == true ]]; then exit 45; fi ;;
    'image inspect --format') printf "%s\\n" "$TAG_COUNT" ;;
    'image inspect '*) grep -Fxq -- "$3" "$IMAGE_TAGS" ;;
    'image tag '*)
        if [[ "$3" == "$FAIL_TAG_ID" ]]; then exit 42; fi
        printf "%s\\n" "$4" >> "$IMAGE_TAGS"
        ;;
esac''',
        "kind": '''printf "kind %s\\n" "$*" >> "$COMMAND_LOG"
if [[ "$1" == create ]]; then
    if [[ "$UMBOD_TEST_CONTENT_BACKEND" == s3 ]]; then
        printf '%s' "$$" > "$HOME/kind-pid"
        if [[ "$HANDLE_TERM" == true ]]; then trap 'exit 1' TERM; fi
        touch "$HOME/creating"
        if [[ "$CANCEL" == true ]]; then
            if [[ "$HANDLE_TERM" == true ]]; then sleep 10; exit 93; fi
            exec sleep 10
        fi
        for attempt in {1..100}; do
            if [[ -f "$HOME/pulling" ]]; then break; fi
            sleep 0.02
        done
        [[ -f "$HOME/pulling" ]] || exit 92
    fi
    printf 'create finished\\n' >> "$COMMAND_LOG"
    exit "$CREATE_STATUS"
fi
if [[ "$1" == load && "$FAIL_LOAD" == true ]]; then sleep "$LOAD_DELAY"; exit 41; fi''',
        "kubectl": '''if [[ "$3" == port-forward ]]; then exec sleep 15; fi
if [[ "$3" == get && "$4" == deployment/umbod-core && "$6" == *UMBOD_PUBLIC_SITE_ORIGIN* ]]; then
    printf '%s' 'https://umbod.test'
fi
if [[ "$3" =~ ^(exec|scale|wait|patch)$ ]]; then printf '%s\\n' "$*" >> "$COMMAND_LOG"; fi''',
        "helm": 'printf "helm %s\\n" "$*" >> "$COMMAND_LOG"\n'
        'if [[ "$3" == test ]]; then exit 43; fi',
        "curl": "true",
        "uv": '''case "$4" in
    */select_tests.py) printf '%s\\n' "$STAGES" ;;
    */setup_personal_runtime.py)
        printf '%s\\n' "$*" >> "$COMMAND_LOG"
        if [[ "$5" == --add-signed-workers ]]; then exit 0; fi
        for name in bearer-a bearer-b bearer-member; do echo test > "$5/$name"; done ;;
    *) if [[ "$3" == pytest ]]; then printf '%s\\n' "$*" >> "$COMMAND_LOG"; fi ;;
esac''',
        "python3": 'if [[ "$*" == *CLOCK_MONOTONIC* && "$FAIL_CLOCK" == true ]]; then exit 90; fi\n'
        'if [[ "$1" == */bootstrap.py || "$1" == */wait_for_forwards.py ]]; then exit 0; fi\n'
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
        "FAIL_VALIDATION": "false",
        "CREATE_STATUS": "0",
        "CANCEL": "false",
        "HANDLE_TERM": "false",
        "LOAD_DELAY": "0",
        "HOST_PYTHON3": shutil.which("python3") or sys.executable,
        "FAIL_CLOCK": "false",
        "UMBOD_TEST_KIND_CLUSTER_NAME": "umbod-runtime-unit-test",
    }


@pytest.mark.parametrize("stages", [("development",), ("unmapped_identity",), ("signed_identity", "codemode")])
def test_targeted_run_executes_only_collected_stages_and_required_setup(
    runner_environment: dict[str, str], stages: tuple[str, ...],
) -> None:
    runner_environment.update(FAIL_LOAD="false", STAGES="\n".join(stages))
    result = run_runtime("--feature", "connectors", environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 0, result.stderr
    assert [line.split(" -m ")[1] for line in commands if " pytest " in line] == [
        f"live_{stage} live_runtime_tests/connectors" for stage in stages
    ]
    assert ("phase=signed_identity_setup " in result.stderr) == (stages != ("development",))
    assert ("phase=signed_identity_bootstrap " in result.stderr) == ("signed_identity" in stages)
    assert not any(" test umbod " in line for line in commands)
    assert "kind delete cluster --name umbod-runtime-unit-test" in commands


def test_signed_mapping_and_exposure_precede_isolated_installed_upgrades(runner_environment: dict[str, str]) -> None:
    stages = ("development", "unmapped_identity", "signed_identity", "deferred", "codemode", "installed")
    runner_environment.update(FAIL_LOAD="false", STAGES="\n".join(stages))
    result = run_runtime("--feature", "connectors", environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 0, result.stderr
    assert [line.split(" -m ")[1] for line in commands if " pytest " in line] == [
        f"live_{stage} live_runtime_tests/connectors" for stage in (*stages, "installed", "installed")
    ]
    assert result.stderr.index("phase=pytest_unmapped_identity ") < result.stderr.index("phase=signed_identity_bootstrap ")
    assert result.stderr.index("phase=signed_identity_bootstrap ") < result.stderr.index("phase=pytest_signed_identity ")
    codemode = next(index for index, line in enumerate(commands) if "live_codemode " in line)
    assert not any(" upgrade umbod " in line or " scale deployment/" in line for line in commands[:codemode])


@pytest.mark.parametrize("arguments", [(), ("--prebuilt-images", *IMAGE_IDS)])
def test_installed_rollouts_share_one_target_without_echo_bootstrap(
    runner_environment: dict[str, str], arguments: tuple[str, ...],
) -> None:
    runner_environment.update(FAIL_LOAD="false", STAGES="installed")
    result = run_runtime("--stage", "installed", *arguments, environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 0, result.stderr
    assert [line.split(" -m ")[1] for line in commands if " pytest " in line] == [
        "live_installed live_runtime_tests"
    ] * 3
    assert "phase=signed_identity_bootstrap " not in result.stderr
    upgrades = [line for line in commands if " upgrade umbod " in line]
    assert len(upgrades) == 3
    install, = [line for line in commands if " install umbod " in line]
    assert "installed-values.yaml" not in install
    assert "UMBOD_OTLP_ALLOW_UNAUTHENTICATED=true" in install
    assert not any("UMBOD_INSTALLED_CONNECTORS" in line for line in commands)
    previous = commands.index(install)
    for generation, upgrade in enumerate(upgrades, 1):
        rollout = commands.index(upgrade)
        assert any("scale deployment/umbod-core --replicas=0" in line for line in commands[previous:rollout])
        assert any("wait --for=delete pod" in line for line in commands[previous:rollout])
        assert "installed-values.yaml" in upgrade
        assert "UMBOD_OTLP_ALLOW_UNAUTHENTICATED" not in upgrade
        assert f"--set installedConnectors.generation={generation}" in upgrade
        assert ("--set-json installedConnectors.packages=[]" in upgrade) == (generation == 3)
        assert upgrade.endswith("-a" if generation == 1 else "-b")
        assert commands[rollout + 1].endswith("--add-signed-workers")
        assert commands[rollout + 2].endswith("-- python - greeter")
        assert commands[rollout + 3].endswith("-- python - mixed")
        assert "live_installed" in commands[rollout + 4]
        previous = rollout + 4
        assert f"phase=installed_{generation}_rollout " in result.stderr
        assert f"phase=installed_{generation}_pytest " in result.stderr


def test_empty_selection_fails_before_build_or_cluster_creation(runner_environment: dict[str, str]) -> None:
    result = run_runtime("--feature", "missing", environment=runner_environment)

    assert result.returncode == 2
    assert not Path(runner_environment["COMMAND_LOG"]).exists()


def test_conflicting_readiness_profiles_fail_before_cluster_creation(runner_environment: dict[str, str]) -> None:
    result = run_runtime("--fast-readiness", "--standard-readiness", environment=runner_environment)

    assert result.returncode == 2
    assert not Path(runner_environment["COMMAND_LOG"]).exists()


def test_source_mode_loads_derived_images_and_frontend_only(runner_environment: dict[str, str]) -> None:
    result = run_runtime(environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 41
    builds = [command for command in commands if command.startswith("docker build --tag ")]
    tags = [command.split()[3] for command in builds]
    base, frontend, first, second = tags
    assert len(set(tags)) == 4
    for build, version in zip(builds[2:], ("A", "B"), strict=True):
        assert f"--build-arg CORE_IMAGE={base}" in build
        assert build.endswith(f"/packages/{version}")
    assert f"kind load docker-image --name umbod-runtime-unit-test {first} {frontend} {second}" in commands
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
    assert f"--set-string core.image.tag={aliases[0].split(':')[1]}" in install
    assert f"core.image.repository={aliases[0].split(':')[0]},frontend.image.tag={aliases[1].split(':')[1]}" in install
    validations = [command for command in commands if "connectors validate-sources" in command]
    assert len(validations) == 3
    for command, image, package in zip(validations, (aliases[0], aliases[0], aliases[2]), ("echo", "greeter", "greeter"), strict=True):
        assert f"--network none --entrypoint umbod {image}" in command
        assert command.endswith(f"--dist-info /opt/umbod-connectors/kind-{package}/kind_{package}-1.0.dist-info")
    assert ("--set readinessProbe.initialDelaySeconds=0,readinessProbe.periodSeconds=2" in install) == fast_readiness
    assert [command for command in commands if command.startswith("docker image rm ")] == [
        f"docker image rm {alias}" for alias in aliases
    ]
    assert "kind delete cluster --name umbod-runtime-unit-test" in commands


def test_failed_source_validation_stops_before_image_import_and_cleans_tags(runner_environment: dict[str, str]) -> None:
    runner_environment["FAIL_VALIDATION"] = "true"
    result = run_runtime("--prebuilt-images", *IMAGE_IDS, environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 45
    assert not any(command.startswith(("kind load ", "helm ")) for command in commands)
    assert len([command for command in commands if command.startswith("docker image rm ")]) == 3
    assert "kind delete cluster --name umbod-runtime-unit-test" in commands


def test_failed_image_import_reports_failed_phase_and_successful_cleanup(runner_environment: dict[str, str]) -> None:
    runner_environment["LOAD_DELAY"] = "0.1"

    result = run_runtime(environment=runner_environment)

    records = re.findall(r"^Kind runtime timing: phase=(\w+) wall_seconds=(\d+\.\d{3}) exit_status=(\d+)$", result.stderr, re.MULTILINE)
    assert result.returncode == 41
    phases = [(phase, status) for phase, _, status in records]
    assert phases[0] == ("preflight", "0")
    assert sorted(phases[1:3]) == [("image_preparation", "0"), ("kind_create", "0")]
    assert phases[3:] == [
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
    assert created_alias.startswith("umbod-kind-core:kind-run-")
    assert [command for command in commands if command.startswith("docker image rm ")] == [
        f"docker image rm {created_alias}"
    ]
    assert commands.index("create finished") < commands.index("kind delete cluster --name umbod-runtime-unit-test")
    assert not any(command.startswith("kind load ") for command in commands)
    assert re.search(r"phase=image_preparation .* exit_status=42", result.stderr)


@pytest.mark.parametrize("arguments", [(), ("--prebuilt-images", *IMAGE_IDS)])
def test_s3_pull_overlaps_cluster_creation_before_import(
    runner_environment: dict[str, str], arguments: tuple[str, ...],
) -> None:
    runner_environment["UMBOD_TEST_CONTENT_BACKEND"] = "s3"

    result = run_runtime(*arguments, environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 41
    load = next(command for command in commands if command.startswith("kind load "))
    assert commands.index("create finished") < commands.index(load)
    fixture = load.split()[-1]
    assert fixture.startswith("umbod-kind-s3:")
    assert (f"docker image rm {fixture}" in commands) == bool(arguments)


def test_failed_creation_skips_import_and_cleans_up_prebuilt_tags(runner_environment: dict[str, str]) -> None:
    runner_environment["CREATE_STATUS"] = "44"

    result = run_runtime("--prebuilt-images", *IMAGE_IDS, environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 44
    assert re.search(r"phase=kind_create .* exit_status=44", result.stderr)
    assert not any(command.startswith(("kind load ", "kind delete ")) for command in commands)
    assert len([command for command in commands if command.startswith("docker image rm ")]) == 3


@pytest.mark.parametrize("handle_term", ["false", "true"])
def test_cancellation_reaps_pull_and_creation_before_cleanup(runner_environment: dict[str, str], handle_term: str) -> None:
    runner_environment.update(UMBOD_TEST_CONTENT_BACKEND="s3", CANCEL="true", HANDLE_TERM=handle_term)

    result = run_runtime(environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 143
    assert re.search(r"phase=kind_create .* exit_status=143", result.stderr)
    assert re.search(r"phase=image_preparation .* exit_status=143", result.stderr)
    assert "kind delete cluster --name umbod-runtime-unit-test" in commands
    assert not any(command.startswith("kind load ") for command in commands)
    for name in ("docker-pid", "kind-pid"):
        pid = int((Path(runner_environment["HOME"]) / name).read_text())
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_untagged_image_is_rejected_before_kind_creation(runner_environment: dict[str, str]) -> None:
    runner_environment["TAG_COUNT"] = "0"

    result = run_runtime("--prebuilt-images", *IMAGE_IDS, environment=runner_environment)
    commands = Path(runner_environment["COMMAND_LOG"]).read_text().splitlines()

    assert result.returncode == 1
    assert "must exist locally with at least one tag" in result.stderr
    assert not any(command.startswith(("kind ", "docker image tag ")) for command in commands)
