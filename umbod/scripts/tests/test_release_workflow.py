import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml


@pytest.fixture
def workflow() -> str:
    return (Path(__file__).resolve().parents[3] / ".github/workflows/umbod-release.yml").read_text()


@pytest.fixture
def jobs(workflow: str) -> dict[str, Any]:
    return yaml.safe_load(workflow)["jobs"]


@pytest.mark.parametrize("job", ["python-build", "website"])
def test_release_build_pins_bun(jobs: dict[str, Any], job: str) -> None:
    steps = jobs[job]["steps"]
    setup = [step for step in steps if step.get("uses") == "oven-sh/setup-bun@v2"]
    assert [step["with"]["bun-version"] for step in setup] == ["1.5.0"]


def test_release_workflow_only_accepts_umbod_tag_pushes(workflow: str) -> None:
    trigger = workflow.split("on:\n", 1)[1].split("\nconcurrency:", 1)[0]
    assert trigger == "  push:\n    tags:\n      - 'umbod-v*'\n"
    assert "inputs." not in workflow
    assert "group: umbod-release-${{ github.ref }}\n  cancel-in-progress: false" in workflow


def test_release_workflow_derives_all_versions_from_full_tag(workflow: str) -> None:
    assert 'python3 umbod/scripts/release_versions.py --tag "${GITHUB_REF_NAME}" --metadata release-metadata.json >> "${GITHUB_OUTPUT}"' in workflow
    for version in ("sdk_version", "image_version", "chart_version"):
        assert f"{version}: ${{{{ steps.resolve.outputs.{version} }}}}" in workflow
    for obsolete in ("--latest", "--shared", "--increment", "--bootstrap", "highest_common", "chart_image_version"):
        assert obsolete not in workflow


def test_release_workflow_verifies_tag_commit_on_main_with_exact_successful_push_ci(workflow: str) -> None:
    plan = workflow.split("\n  sdk-publish:", 1)[0]
    assert "fetch-depth: 0" in plan
    assert '"${GITHUB_EVENT_NAME}" == "push"' in plan
    assert '"${GITHUB_REF}" == refs/tags/umbod-v*' in plan
    assert 'release_sha="$(git rev-parse HEAD^{commit})"' in plan
    assert "git fetch origin main:refs/remotes/origin/main" in plan
    assert 'git merge-base --is-ancestor "${release_sha}" refs/remotes/origin/main' in plan
    assert "actions/workflows/umbod-ci.yml/runs?head_sha=${release_sha}&branch=main&status=success" in plan
    assert '.head_sha ==' in plan
    assert '.head_branch == "main" and .event == "push" and .conclusion == "success"' in plan
    assert '[[ "${count}" -gt 0 ]]' in plan
    assert plan.index('echo "release_sha=${release_sha}"') > plan.index('[[ "${count}" -gt 0 ]]')
    assert "release_sha: ${{ steps.provenance.outputs.release_sha }}" in plan


def test_release_workflow_uses_verified_commit_for_all_publication_sources(workflow: str) -> None:
    publication = workflow.split("\n  python-build:", 1)[1]
    assert publication.count("uses: actions/checkout@v6") == 4
    assert publication.count("ref: ${{ needs.plan.outputs.release_sha }}") == 4
    assert "org.opencontainers.image.revision=${{ needs.plan.outputs.release_sha }}" in publication
    assert "github.sha" not in workflow


def test_release_workflow_builds_before_publishing_sdk_app_images_and_chart(jobs: dict[str, Any]) -> None:
    assert jobs["python-build"]["needs"] == "plan"
    assert jobs["sdk-publish"]["needs"] == "python-build"
    assert jobs["app-publish"]["needs"] == "sdk-publish"
    assert jobs["images"]["needs"] == ["plan", "app-publish"]
    assert jobs["chart"]["needs"] == ["plan", "images"]
    assert jobs["website"]["needs"] == ["plan", "chart"]
    for name in ("python-build", "sdk-publish", "app-publish", "images", "chart", "website"):
        assert "if" not in jobs[name]
        assert "continue-on-error" not in jobs[name]
    images = jobs["images"]["strategy"]["matrix"]["include"]
    assert {image["name"] for image in images} == {"connector-builder", "core", "frontend"}


@pytest.mark.parametrize("package", ["sdk", "app"])
def test_release_workflow_trusted_publisher_downloads_only_its_verified_package(jobs: dict[str, Any], package: str) -> None:
    build = jobs["python-build"]
    publish = jobs[f"{package}-publish"]
    assert "id-token" not in build.get("permissions", {})
    assert publish["permissions"]["id-token"] == "write"
    assert publish["environment"] == "umbod-pypi"
    download, upload = publish["steps"]
    assert download["uses"].startswith("actions/download-artifact@")
    assert download["with"] == {"name": f"{package}-dist", "path": "dist"}
    assert upload == {"uses": "pypa/gh-action-pypi-publish@release/v1"}


def test_release_workflow_builds_frontend_and_smokes_same_version_distributions(jobs: dict[str, Any]) -> None:
    steps = jobs["python-build"]["steps"]
    sdk, frontend, app, smoke, startup = (step for step in steps if "run" in step)
    assert {step["env"]["VERSION"] for step in (sdk, app, smoke)} == {"${{ needs.plan.outputs.sdk_version }}"}
    assert frontend["working-directory"] == "umbod/frontend"
    assert "bun install --frozen-lockfile\nbun run build" in frontend["run"]
    assert app["working-directory"] == "umbod/api"
    assert 'uv add --frozen "umbod-sdk==${VERSION}"' in app["run"]
    assert app["env"]["IMAGE_VERSION"] == smoke["env"]["IMAGE_VERSION"] == "${{ needs.plan.outputs.image_version }}"
    assert app["env"]["RELEASE_SHA"] == smoke["env"]["RELEASE_SHA"] == "${{ needs.plan.outputs.release_sha }}"
    assert 'src/umbod/build_identity.py' in app["run"]
    assert 'assert (UMBOD_RELEASE, UMBOD_REVISION) == (release, revision)' in smoke["run"]
    assert 'UMBOD_FRONTEND_BUILD_DIR="${GITHUB_WORKSPACE}/umbod/frontend/build"' in app["run"]
    assert 'uv build --wheel --no-sources --out-dir "${RUNNER_TEMP}/app-dist"' in app["run"]
    assert 'uv pip install --python release-smoke/bin/python "${sdk_wheels[0]}" "${app_wheels[0]}"' in smoke["run"]
    assert 'validate_frontend_assets()' in smoke["run"]
    assert "release-smoke/bin/umbod-sdk --help" in smoke["run"]
    assert "release-smoke/bin/umbod local serve --help" in smoke["run"]
    assert '"release-smoke/bin/umbod", "local", "serve"' in startup["run"]
    assert 'assert config["mode"] == "local"' in startup["run"]
    assert 'assert profile["user"]["email"] == "local@umbod.invalid"' in startup["run"]
    assert 'assert profile["user"]["name"] == "Local mode"' in startup["run"]
    assert [step["with"]["name"] for step in steps[-2:]] == ["sdk-dist", "app-dist"]


def test_release_workflow_checks_exact_registry_collisions_and_fails_lookup_errors(workflow: str) -> None:
    plan = workflow.split("\n  python-build:", 1)[0]
    assert "for package in umbod umbod-frontend umbod-connector-builder; do" in plan
    assert 'tags="$(package_tags "${package}")"' in plan
    assert 'grep -Fxq "${IMAGE_VERSION}" <<< "${tags}"' in plan
    assert 'chart_tags="$(package_tags \'charts/umbod\')"' in plan
    assert 'grep -Fxq "${CHART_VERSION}" <<< "${chart_tags}"' in plan
    assert "per_page=100&page=${page}" in plan
    assert '[[ "${count}" -lt 100 ]] && break' in plan
    assert "page=$((page + 1))" in plan
    assert 'if [[ "${status}" == "404" && "${page}" == 1 ]]' in plan
    assert '[[ "${status}" == "200" ]] ||' in plan
    assert "GHCR lookup failed" in plan
    assert "return 1;" in plan
    assert "helm show" not in plan


@pytest.mark.parametrize(
    ("sdk_status", "app_status", "error"),
    [
        ("404", "404", ""),
        ("200", "404", "PyPI umbod-sdk 0.1.0b1 already exists"),
        ("404", "200", "PyPI umbod 0.1.0b1 already exists"),
        ("503", "404", "PyPI preflight failed for umbod-sdk with HTTP 503"),
        ("404", "503", "PyPI preflight failed for umbod with HTTP 503"),
    ],
)
def test_release_workflow_only_accepts_versions_absent_from_both_pypi_projects(
    jobs: dict[str, Any], tmp_path: Path, sdk_status: str, app_status: str, error: str
) -> None:
    stub = tmp_path / "curl-stub.bash"
    stub.write_text(
        'curl() {\n'
        '  case "${@: -1}" in\n'
        '    https://api.github.com/orgs/computerlovetech/packages/container/*) printf 404 ;;\n'
        '    https://pypi.org/pypi/umbod-sdk/0.1.0b1/json) printf %s "$SDK_STATUS" ;;\n'
        '    https://pypi.org/pypi/umbod/0.1.0b1/json) printf %s "$APP_STATUS" ;;\n'
        '    *) return 1 ;;\n'
        '  esac\n'
        '}\n'
    )
    preflight = next(step for step in jobs["plan"]["steps"] if step.get("name") == "Ensure release versions are unpublished")
    result = subprocess.run(
        ["bash", "-c", preflight["run"]],
        env={
            **os.environ,
            "BASH_ENV": str(stub),
            "GH_TOKEN": "unused",
            "SDK_VERSION": "0.1.0b1",
            "IMAGE_VERSION": "0.1.0-beta.1",
            "CHART_VERSION": "0.1.0-beta.1",
            "SDK_STATUS": sdk_status,
            "APP_STATUS": app_status,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (1 if error else 0)
    assert result.stderr.strip() == error


def test_release_workflow_preserves_sdk_stamping_and_multiarch_images(workflow: str) -> None:
    assert 'uv version --frozen "${VERSION}"' in workflow
    assert "uv build --no-sources" in workflow
    assert "/PKG-INFO" in workflow
    assert "-m scripts.stamp_sdk_version packages/umbod-sdk/pyproject.toml umbod/api/uv.lock" in workflow
    assert 'actual="$(docker run --rm --entrypoint python' in workflow
    assert '[[ "${actual}" == "${SDK_VERSION}" ]]' in workflow
    assert "platforms: linux/amd64,linux/arm64" in workflow
    assert "tags: ${{ matrix.image }}:${{ needs.plan.outputs.image_version }}" in workflow
    assert "org.opencontainers.image.umbod.sdk.version=${{ needs.plan.outputs.sdk_version }}" in workflow
    assert 'format(\'UMBOD_RELEASE={0}\', needs.plan.outputs.image_version)' in workflow


def test_release_excludes_connector_fixtures_before_publishing_images(jobs: dict[str, Any]) -> None:
    steps = jobs["images"]["steps"]
    verification = next(index for index, step in enumerate(steps) if step.get("name") == "Verify SDK in local image")
    publish = next(index for index, step in enumerate(steps) if "build-push-action" in step.get("uses", ""))
    assert verification < publish
    assert steps[verification]["if"] == "${{ matrix.name != 'frontend' }}"
    command = steps[verification]["run"]
    assert "extra_metadata/umbod-sources.json" in command
    assert "/opt/umbod-connector-sdk/tests" in command
    assert "/opt/umbod-connectors" in command


def test_release_smoke_tests_the_core_image_in_local_mode_before_publishing(jobs: dict[str, Any]) -> None:
    images = jobs["images"]
    core, = (entry for entry in images["strategy"]["matrix"]["include"] if entry["name"] == "core")
    assert (core["image"], core["file"]) == ("ghcr.io/computerlovetech/umbod", "umbod/api/Dockerfile")
    smoke = next(index for index, step in enumerate(images["steps"]) if step.get("name") == "Smoke test core image in Local mode")
    publish = next(index for index, step in enumerate(images["steps"]) if "build-push-action" in step.get("uses", ""))
    assert smoke < publish
    assert images["steps"][smoke]["if"] == "${{ matrix.name == 'core' }}"


def test_release_workflow_stamps_and_validates_chart_with_same_image_version(workflow: str) -> None:
    chart = workflow.split("\n  chart:", 1)[1].split("\n  website:", 1)[0]
    assert chart.count("IMAGE_VERSION: ${{ needs.plan.outputs.image_version }}") == 2
    assert "VERSION: ${{ needs.plan.outputs.chart_version }}" in chart
    assert 'f"version: {version}"' in chart
    assert 'appVersion: "{image_version}"' in chart
    assert "repository: ghcr.io/computerlovetech/umbod" in chart
    assert "repository: ghcr.io/computerlovetech/umbod-frontend" in chart
    assert '"${RUNNER_TEMP}/umbod/scripts/validate.sh"' in chart
    assert chart.index("scripts/validate.sh") < chart.index("helm package") < chart.index("scripts/validate-connectors.py") < chart.index("helm push")
    assert 'shown="$(helm show chart' in chart



def test_release_metadata_validation_precedes_artifact_publication(workflow: str) -> None:
    plan = workflow.split("\n  python-build:", 1)[0]
    validation = 'python3 umbod/scripts/release_versions.py --tag "${GITHUB_REF_NAME}" --metadata release-metadata.json'
    assert plan.index(validation) < plan.index("Ensure release versions are unpublished")
    assert workflow.index(validation) < workflow.index("Build and verify Python distributions")
