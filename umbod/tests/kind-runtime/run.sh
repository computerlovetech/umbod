#!/usr/bin/env bash

set -Eeuo pipefail

script_directory="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
app_directory="$(cd "${script_directory}/../.." && pwd)"
repository_directory="$(cd "${app_directory}/.." && pwd)"
chart_directory="${app_directory}/deploy/helm/umbod"
cluster_name="${UMBOD_TEST_KIND_CLUSTER_NAME:-}"
release_name="umbod"
cluster_created=false
core_repository=ghcr.io/computerlovetech/umbod
frontend_repository=ghcr.io/computerlovetech/umbod-frontend
fixture_repository=umbod-kind-core
image_tag=ci
image_mode=source
readiness_profile=""
selection=()
pytest_target=live_runtime_tests
stage_filter=""
selected_stages=""
prebuilt_image_ids=()
temporary_images=()

usage() {
    printf '%s\n' \
        "Usage: $0 [--fast-readiness | --standard-readiness] [--prebuilt-images CORE_A_ID FRONTEND_ID CORE_B_ID]" \
        '       [--feature DIRECTORY | --test FILE[::NODE]] [--stage STAGE]' \
        'Paths are relative to umbod/api/live_runtime_tests. Targeted runs do not replace full verification.' \
        'Stages: local, unmapped_identity, signed_identity, deferred, codemode, installed.' \
        'Kind uses fast readiness by default. Use --standard-readiness for chart defaults.' \
        "By default, derives ${fixture_repository}:ci-a and :ci-b from ${core_repository}:ci and builds ${frontend_repository}:ci." \
        'To reuse tagged local builds, pass their full sha256 image IDs (shown by docker image ls --no-trunc).'
}

if [[ $# -eq 1 && ( "$1" == --help || "$1" == -h ) ]]; then
    usage
    exit 0
fi
while [[ $# -gt 0 ]]; do
    case "$1" in
        --feature|--test)
            if [[ $# -lt 2 || -z "$2" || "${pytest_target}" != live_runtime_tests ]]; then usage >&2; exit 2; fi
            pytest_target="live_runtime_tests/$2"
            selection+=("$1" "$2")
            shift 2
            ;;
        --stage)
            if [[ $# -lt 2 || -z "$2" || -n "${stage_filter}" ]]; then usage >&2; exit 2; fi
            stage_filter="$2"
            selection+=("$1" "$2")
            shift 2
            ;;
        --fast-readiness|--standard-readiness)
            if [[ -n "${readiness_profile}" ]]; then usage >&2; exit 2; fi
            readiness_profile="${1%-readiness}"
            readiness_profile="${readiness_profile#--}"
            shift
            ;;
        --prebuilt-images)
            if [[ $# -lt 4 || "${image_mode}" == prebuilt ]]; then usage >&2; exit 2; fi
            prebuilt_image_ids=("$2" "$3" "$4")
            for image_id in "${prebuilt_image_ids[@]}"; do
                if [[ ! "${image_id}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
                    printf '%s\n' 'Prebuilt images must be specified by full sha256 image IDs.' >&2
                    exit 2
                fi
            done
            image_mode=prebuilt
            shift 4
            ;;
        *) usage >&2; exit 2 ;;
    esac
done
readiness_profile="${readiness_profile:-fast}"

monotonic_ms() {
    python3 -c 'from time import CLOCK_MONOTONIC, clock_gettime_ns; import sys; sys.stdout.write(str(clock_gettime_ns(CLOCK_MONOTONIC) // 1_000_000))' \
        2>/dev/null || printf '%s' unavailable
}

report_phase() {
    local phase_name="$1" started_ms="$2" ended_ms="$3" status="$4"
    local wall_seconds=unavailable elapsed_ms
    if [[ "${started_ms}" =~ ^[0-9]+$ && "${ended_ms}" =~ ^[0-9]+$ ]] && ((ended_ms >= started_ms)); then
        elapsed_ms=$((ended_ms - started_ms))
        printf -v wall_seconds '%d.%03d' "$((elapsed_ms / 1000))" "$((elapsed_ms % 1000))"
    fi
    printf 'Kind runtime timing: phase=%s wall_seconds=%s exit_status=%s\n' \
        "${phase_name}" "${wall_seconds}" "${status}" >&2 || true
}

run_started_ms="$(monotonic_ms)"
phase_started_ms="${run_started_ms}"
phase=preflight
start_phase() {
    local next_phase="$1" now_ms
    now_ms="$(monotonic_ms)"
    if [[ -n "${phase}" ]]; then
        report_phase "${phase}" "${phase_started_ms}" "${now_ms}" 0
    fi
    phase="${next_phase}"
    phase_started_ms="${now_ms}"
}

includes_stage() {
    [[ ${#selection[@]} -eq 0 ]] || grep -Fxq -- "$1" <<< "${selected_stages}"
}

run_pytest() {
    (cd "${app_directory}/api" && uv run --locked pytest --durations=10 -n 0 --tb=short -m "live_$1" "${pytest_target}")
}

forward_pids=()
forward_arguments=()

start_forward() {
    local name="$1" resource="$2" ports="$3" url="$4"
    local log="${host_temporary_directory}/forward-${phase}-${name}.log"
    kubectl --context "${kube_context}" port-forward "${resource}" "${ports}" --address 127.0.0.1 9>&- >"${log}" 2>&1 &
    local pid=$!
    forward_pids+=("${pid}")
    forward_arguments+=(--forward "${name}" "${pid}" "${url}")
}

stop_forwards() {
    local pid
    if [[ -n "${forward_pids[0]:-}" ]]; then
        for pid in "${forward_pids[@]}"; do
            kill "${pid}" 2>/dev/null || true
            wait "${pid}" 2>/dev/null || true
        done
    fi
    forward_pids=()
    forward_arguments=()
}

wait_for_forwards() {
    python3 "${script_directory}/wait_for_forwards.py" "${forward_arguments[@]}"
}

host_temporary_directory=""

create_pid=""
image_pid=""

join_cluster_creation() {
    local status=0
    wait "${create_pid}" || status=$?
    create_pid=""
    if [[ "${status}" == 0 || "${status}" == 143 ]]; then
        cluster_created=true
    fi
    return "${status}"
}

finish() {
    exit_status=$?
    trap - EXIT
    trap '' INT TERM
    local teardown_started_ms ended_ms cleanup_status=0
    teardown_started_ms="$(monotonic_ms)"
    if [[ -n "${phase}" ]]; then
        report_phase "${phase}" "${phase_started_ms}" "${teardown_started_ms}" "${exit_status}"
    fi
    if [[ -n "${image_pid}" ]]; then
        kill -TERM -- "-${image_pid}" 2>/dev/null || true
        wait "${image_pid}" 2>/dev/null || true
    fi
    if [[ -n "${create_pid}" ]]; then
        if [[ "${exit_status}" == 130 || "${exit_status}" == 143 ]]; then
            kill -TERM -- "-${create_pid}" 2>/dev/null || true
        fi
        join_cluster_creation || true
    fi
    stop_forwards
    if [[ ${exit_status} -ne 0 && -n "${host_temporary_directory}" ]]; then
        local log
        for log in "${host_temporary_directory}"/forward-*.log; do
            [[ -f "${log}" ]] || continue
            printf 'Kind runtime port-forward: %s\n' "${log##*/}" >&2
            tail -n 20 "${log}" | python3 "${script_directory}/check_secret_logs.py" --diagnostics >&2 || true
        done
    fi
    if [[ "${cluster_created}" == "true" ]]; then
        if [[ ${exit_status} -ne 0 ]]; then
            kubectl --context "${kube_context}" get pods,deployments,services -o wide || true
            kubectl --context "${kube_context}" describe pods \
                | python3 "${script_directory}/check_secret_logs.py" --diagnostics || true
            kubectl --context "${kube_context}" logs --all-containers --prefix --tail=150 -l "app.kubernetes.io/instance=${release_name}" \
                | python3 "${script_directory}/check_secret_logs.py" --diagnostics || true
        fi
        if [[ "${UMBOD_TEST_KIND_KEEP_CLUSTER:-false}" == "true" ]]; then
            printf 'Retained Kind cluster: %s. Use kind export kubeconfig --name %s to access it.\n' "${cluster_name}" "${cluster_name}"
        fi
    fi
    if [[ -n "${cluster_registration:-}" ]] && ! cleanup_registration "${cluster_registration}" "${cluster_created}"; then
        printf 'Failed to clean up Kind cluster: %s\n' "${cluster_name}" >&2
        cleanup_status=1
    fi
    if [[ -n "${temporary_images[0]:-}" ]]; then
        for temporary_image in "${temporary_images[@]}"; do
            if docker image inspect "${temporary_image}" >/dev/null 2>&1 \
                && ! docker image rm "${temporary_image}" >/dev/null; then
                printf 'Failed to remove temporary image tag: %s\n' "${temporary_image}" >&2
                cleanup_status=1
            fi
        done
    fi
    if [[ -n "${host_temporary_directory}" ]] && ! rm -rf "${host_temporary_directory}"; then
        cleanup_status=1
    fi
    if [[ ${exit_status} -eq 0 ]]; then
        exit_status="${cleanup_status}"
    fi
    ended_ms="$(monotonic_ms)"
    report_phase teardown "${teardown_started_ms}" "${ended_ms}" "${cleanup_status}"
    report_phase total "${run_started_ms}" "${ended_ms}" "${exit_status}"
    exit "${exit_status}"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

export UMBOD_TEST_FILESYSTEM_PREVIEW_MAX_BYTES="${UMBOD_TEST_FILESYSTEM_PREVIEW_MAX_BYTES:-2097152}"
export UMBOD_TEST_CONTENT_BACKEND="${UMBOD_TEST_CONTENT_BACKEND:-local}"
if [[ "${UMBOD_TEST_CONTENT_BACKEND}" != "local" && "${UMBOD_TEST_CONTENT_BACKEND}" != "s3" ]]; then
    printf '%s\n' 'UMBOD_TEST_CONTENT_BACKEND must be local or s3' >&2
    exit 1
fi
if [[ "${UMBOD_TEST_CONTENT_BACKEND}" == "s3" ]]; then
    export UMBOD_TEST_AWS_ACCESS_KEY_ID="$(python3 -c 'import secrets; print(secrets.token_hex(16))')"
    export UMBOD_TEST_AWS_SECRET_ACCESS_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
fi
api_port="${UMBOD_TEST_API_PORT:-28010}"
mcp_port="${UMBOD_TEST_MCP_PORT:-28011}"
admin_mcp_port="${UMBOD_TEST_ADMIN_MCP_PORT:-28017}"
export UMBOD_TEST_ADMIN_MCP_URL="http://127.0.0.1:${admin_mcp_port}/mcp"
otlp_port="${UMBOD_TEST_OTLP_PORT:-24318}"
export UMBOD_TEST_OTLP_BASE_URL="http://127.0.0.1:${otlp_port}"
export UMBOD_TEST_API_BASE_URL="http://127.0.0.1:${api_port}"
export UMBOD_TEST_MCP_URL="http://127.0.0.1:${mcp_port}/mcp"
export UMBOD_TEST_ROOT_SECRET="$(python3 -c 'import secrets; import sys; sys.stdout.write(secrets.token_urlsafe(48))')"
export UMBOD_TEST_BEARER_TOKEN="eyJhbGciOiJub25lIiwidHlwIjoiSldUIn0.eyJzdWIiOiJraW5kLWNpIiwiZW1haWwiOiJraW5kLWNpQGV4YW1wbGUuaW52YWxpZCIsImdyb3VwcyI6WyJhZG1pbiJdfQ."

export UMBOD_TEST_BEARER_TOKEN_B="$(python3 -c 'import base64,json; encode=lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode(); print(encode({"alg":"none","typ":"JWT"})+"."+encode({"sub":"kind-ci-b","email":"kind-ci-b@example.invalid","groups":["admin"]})+".")')"
export UMBOD_TEST_BOOTSTRAP_PATH="${script_directory}/bootstrap.py"
export UMBOD_TEST_API_B_BASE_URL="http://127.0.0.1:${UMBOD_TEST_API_B_PORT:-28015}"
export UMBOD_TEST_MCP_B_URL="http://127.0.0.1:${UMBOD_TEST_MCP_B_PORT:-28013}/mcp"
export UMBOD_TEST_PERSONAL_URL="https://127.0.0.1:${UMBOD_TEST_PERSONAL_PORT:-28443}"

for command_name in docker helm kind kubectl curl uv openssl python3; do
    command -v "${command_name}" >/dev/null
done

if [[ ${#selection[@]} -gt 0 ]]; then
    selected_stages="$(cd "${app_directory}/api" && uv run --locked python "${script_directory}/select_tests.py" "${selection[@]}")"
    if [[ -z "${selected_stages}" ]]; then
        printf '%s\n' 'No live test stages selected' >&2
        exit 2
    fi
    printf 'Targeted Kind run: %s (%s)\n' "${pytest_target}" "${selected_stages//$'\n'/, }"
fi

lock_directory="${HOME}/.cache/umbod"
mkdir -p "${lock_directory}"
exec 9>>"${lock_directory}/kind-runtime.lock"
python3 -c '
import fcntl
import sys

try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit("Another Umbod Kind runtime run is active. Wait for it to finish before retrying; host ports and image tags are shared.")
'

docker_daemon_id="$(docker info --format '{{.ID}}')"
if [[ ! "${docker_daemon_id}" =~ ^[a-zA-Z0-9:-]+$ ]]; then
    printf '%s\n' 'Cannot identify the Docker daemon for Kind cluster recovery' >&2
    exit 1
fi
export KIND_EXPERIMENTAL_PROVIDER=docker
source "${script_directory}/cluster_lifecycle.sh"
recover_clusters
if [[ "${image_mode}" == prebuilt ]]; then
    for image_id in "${prebuilt_image_ids[@]}"; do
        if ! tag_count="$(docker image inspect --format '{{len .RepoTags}}' "${image_id}")" || [[ "${tag_count}" == 0 ]]; then
            printf 'Prebuilt image must exist locally with at least one tag: %s\n' "${image_id}" >&2
            exit 1
        fi
    done
    image_tag="kind-run-$(openssl rand -hex 6)"
fi
cluster_name="${cluster_name:-umbod-runtime-tests-$(openssl rand -hex 6)}"
kube_context="kind-${cluster_name}"
export UMBOD_TEST_KUBE_CONTEXT="${kube_context}"
existing_clusters="$(kind get clusters)"
if grep -Fxq -- "${cluster_name}" <<< "${existing_clusters}"; then
    printf 'Kind cluster already exists: %s. Choose a different UMBOD_TEST_KIND_CLUSTER_NAME.\n' "${cluster_name}" >&2
    exit 1
fi
printf 'Kind runtime cluster: %s (backend=%s images=%s readiness=%s)\n' \
    "${cluster_name}" "${UMBOD_TEST_CONTENT_BACKEND}" "${image_mode}" "${readiness_profile}"

host_temporary_directory="$(mktemp -d)"
export KUBECONFIG="${host_temporary_directory}/kubeconfig"
export UMBOD_TEST_PERSONAL_CA="${host_temporary_directory}/ca.crt"
export UMBOD_TEST_PERSONAL_PROXY_TOKENS="${host_temporary_directory}/proxy-tokens"

prepare_image() {
    docker "$@" &
    image_pid=$!
    local status=0
    wait "${image_pid}" || status=$?
    image_pid=""
    return "${status}"
}

tag_runtime_image() {
    local source_image="$1" target_image="$2"
    if [[ "${image_mode}" == prebuilt ]]; then
        if docker image inspect "${target_image}" >/dev/null 2>&1; then
            printf 'Temporary image tag already exists: %s\n' "${target_image}" >&2
            return 1
        fi
        temporary_images+=("${target_image}")
    fi
    prepare_image image tag "${source_image}" "${target_image}"
}

if [[ "${UMBOD_TEST_KIND_KEEP_CLUSTER:-false}" != true ]]; then
    register_cluster
fi

create_cluster() {
    set +m
    if [[ -n "${cluster_registration}" ]]; then
        set -- --config "${host_temporary_directory}/kind.json"
    fi
    local status=0 cancelled=false
    trap 'cancelled=true' TERM
    kind create cluster --name "${cluster_name}" --image "${UMBOD_KIND_NODE_IMAGE:-kindest/node:v1.32.2}" --wait 2m "$@" || status=$?
    if [[ "${cancelled}" == true ]]; then status=143; fi
    report_phase kind_create "${phase_started_ms}" "$(monotonic_ms)" "${status}"
    return "${status}"
}

start_phase image_preparation
set -m
create_cluster &
create_pid=$!
if [[ "${UMBOD_TEST_CONTENT_BACKEND}" == "s3" ]]; then
    export UMBOD_TEST_S3_IMAGE="umbod-kind-s3:${image_tag}"
    case "$(docker info --format '{{.Architecture}}')" in
        aarch64|arm64) s3_image_digest="sha256:b5ca2f8161b8fb51c44a035ab7709e77faec74c3eb21580beef11b3a8cc3387c" ;;
        x86_64|amd64) s3_image_digest="sha256:42d1514525b3c60ad77b1347a4f2733c1953016e72424dc5ea7a9d59dc8c45b3" ;;
        *) printf '%s\n' 'Unsupported Docker architecture for the test S3 fixture' >&2; exit 1 ;;
    esac
    s3_fixture_image="cgr.dev/chainguard/minio@${s3_image_digest}"
    prepare_image pull "${s3_fixture_image}"
    tag_runtime_image "${s3_fixture_image}" "${UMBOD_TEST_S3_IMAGE}"
fi

images=("${fixture_repository}:${image_tag}-a" "${frontend_repository}:${image_tag}" "${fixture_repository}:${image_tag}-b")
if [[ "${image_mode}" == source ]]; then
    base_image="${core_repository}:${image_tag}"
    prepare_image build --tag "${base_image}" --file "${app_directory}/api/Dockerfile" "${repository_directory}"
    prepare_image build --tag "${images[1]}" "${app_directory}/frontend"
    (cd "${app_directory}/api" && uv run --locked python "${script_directory}/setup_installed_runtime.py" "${host_temporary_directory}/packages")
    for version in A B; do
        if [[ "${version}" == A ]]; then image_index=0; else image_index=2; fi
        prepare_image build --tag "${images[image_index]}" --file "${script_directory}/Dockerfile" \
            --build-arg "CORE_IMAGE=${base_image}" "${host_temporary_directory}/packages/${version}"
    done
else
    for image_index in "${!images[@]}"; do
        tag_runtime_image "${prebuilt_image_ids[image_index]}" "${images[image_index]}"
    done
fi
validate_fixture() {
    local package="$1" image="$2"
    prepare_image run --rm --network none --entrypoint umbod "${image}" connectors validate-sources \
        --dist-info "/opt/umbod-connectors/${package}/${package//-/_}-1.0.dist-info"
}
validate_fixture kind-echo "${images[0]}"
if includes_stage installed; then
    validate_fixture kind-greeter "${images[0]}"
    validate_fixture kind-greeter "${images[2]}"
fi
if [[ "${UMBOD_TEST_CONTENT_BACKEND}" == "s3" ]]; then
    images+=("${UMBOD_TEST_S3_IMAGE}")
fi

start_phase ""
join_cluster_creation
set +m
start_phase image_import
kind load docker-image --name "${cluster_name}" "${images[@]}"

start_phase helm_install
kubectl --context "${kube_context}" create secret generic umbod-ci \
    --from-literal="UMBOD_OIDC_CLIENT_SECRET=kind-disposable-identity-client-secret" \
    --from-literal="UMBOD_MCP_TEST_BEARER_TOKEN=${UMBOD_TEST_BEARER_TOKEN}" \
    --from-literal="UMBOD_MCP_TEST_BEARER_TOKEN_B=${UMBOD_TEST_BEARER_TOKEN_B}" \
    --from-literal="UMBOD_ROOT_SECRET=${UMBOD_TEST_ROOT_SECRET}"
helm_values=(--values "${chart_directory}/ci/kind-values.yaml" --values "${script_directory}/values.yaml")
if [[ "${readiness_profile}" == fast ]]; then
    helm_values+=(--set 'readinessProbe.initialDelaySeconds=0,readinessProbe.periodSeconds=2')
fi
helm_values+=(
    --set-string "core.image.repository=${fixture_repository},frontend.image.tag=${image_tag}"
    --set "config.filesystem.previewMaxBytes=${UMBOD_TEST_FILESYSTEM_PREVIEW_MAX_BYTES}"
    --set-string "core.mcp.administrator.baseUrl=${UMBOD_TEST_ADMIN_MCP_URL%/mcp}"
    --wait --timeout 5m
)
helm --kube-context "${kube_context}" install "${release_name}" "${chart_directory}" \
    "${helm_values[@]}" --set-string "core.image.tag=${image_tag}-a" \
    --set-string core.api.env.UMBOD_OTLP_ALLOW_UNAUTHENTICATED=true
if [[ ${#selection[@]} -eq 0 ]]; then
    start_phase helm_test
    helm --kube-context "${kube_context}" test "${release_name}" --logs --timeout 2m
fi

if [[ "${UMBOD_TEST_CONTENT_BACKEND}" == "s3" ]]; then
    start_phase s3_setup
    (cd "${app_directory}/api" && uv run --locked python "${script_directory}/setup_s3_runtime.py")
fi

start_shared_forwards() {
    start_forward api service/umbod-api "${api_port}:8000" "${UMBOD_TEST_API_BASE_URL}/system/health"
    start_forward mcp service/umbod-mcp "${mcp_port}:8011" "${UMBOD_TEST_MCP_URL%/mcp}/system/health"
    start_forward admin-mcp service/umbod-mcp-administrator "${admin_mcp_port}:8017" "${UMBOD_TEST_ADMIN_MCP_URL%/mcp}/system/health"
    start_forward otlp service/umbod-telemetry "${otlp_port}:4318" "${UMBOD_TEST_OTLP_BASE_URL}/ready"
}

start_local_forwards() {
    start_phase local_health
    start_shared_forwards
    wait_for_forwards
}

if includes_stage local; then
    start_local_forwards
    start_phase local_bootstrap
    python3 "${script_directory}/bootstrap.py"
    start_phase pytest_local
    run_pytest local
    start_phase local_checks
    if [[ "${pytest_target}" == live_runtime_tests ]]; then
        kubectl --context "${kube_context}" logs deployment/umbod-core --container api \
            | python3 "${script_directory}/check_telemetry_logs.py"
        kubectl --context "${kube_context}" exec -i deployment/umbod-core --container api -- python - \
            < "${script_directory}/check_analytics.py"
    fi
    kubectl --context "${kube_context}" logs deployment/umbod-core --container mcp \
        | python3 "${script_directory}/check_secret_logs.py"
    stop_forwards
    if [[ "${selected_stages}" == local ]]; then exit 0; fi
fi

start_phase signed_identity_setup
(cd "${app_directory}/api" && uv run --locked python "${script_directory}/setup_personal_runtime.py" "${host_temporary_directory}")
IFS= read -r UMBOD_TEST_BEARER_TOKEN < "${host_temporary_directory}/bearer-a"
IFS= read -r UMBOD_TEST_BEARER_TOKEN_B < "${host_temporary_directory}/bearer-b"
IFS= read -r UMBOD_TEST_MEMBER_BEARER_TOKEN < "${host_temporary_directory}/bearer-member"
export UMBOD_TEST_BEARER_TOKEN UMBOD_TEST_BEARER_TOKEN_B UMBOD_TEST_MEMBER_BEARER_TOKEN
UMBOD_TEST_PUBLIC_SITE_ORIGIN="$(kubectl --context "${kube_context}" get deployment/umbod-core \
    -o 'jsonpath={.spec.template.spec.containers[?(@.name=="api")].env[?(@.name=="UMBOD_PUBLIC_SITE_ORIGIN")].value}')"
[[ -n "${UMBOD_TEST_PUBLIC_SITE_ORIGIN}" ]]
export UMBOD_TEST_PUBLIC_SITE_ORIGIN
start_signed_forwards() {
    start_shared_forwards
    start_forward mcp-b deployment/umbod-core "${UMBOD_TEST_MCP_B_PORT:-28013}:8013" "${UMBOD_TEST_MCP_B_URL%/mcp}/system/health"
    start_forward api-b deployment/umbod-core "${UMBOD_TEST_API_B_PORT:-28015}:8015" "${UMBOD_TEST_API_B_BASE_URL}/system/health"
    start_forward personal deployment/personal-runtime "${UMBOD_TEST_PERSONAL_PORT:-28443}:8443" "${UMBOD_TEST_PERSONAL_URL}/health"
    wait_for_forwards
}
start_phase signed_identity_health
start_signed_forwards
if includes_stage unmapped_identity; then
    start_phase pytest_unmapped_identity
    run_pytest unmapped_identity
    if ! includes_stage signed_identity && ! includes_stage deferred && ! includes_stage codemode && ! includes_stage installed; then exit 0; fi
fi
bootstrap_signed_identity() {
    (cd "${app_directory}/api" && uv run --locked python -c '
import os
import runpy
import sys
from urllib.request import build_opener, install_opener
opener = build_opener()
opener.addheaders = [("Authorization", "Bearer " + os.environ["UMBOD_TEST_BEARER_TOKEN"])]
install_opener(opener)
bootstrap = runpy.run_path(os.environ["UMBOD_TEST_BOOTSTRAP_PATH"])
if sys.argv[1] == "all":
    bootstrap["main"]()
bootstrap["seed_signed_group_mappings"](os.environ["UMBOD_TEST_API_BASE_URL"])
' "$1")
}
if includes_stage signed_identity || includes_stage deferred || includes_stage codemode; then
    start_phase signed_identity_bootstrap
    bootstrap_signed_identity all
fi
if includes_stage signed_identity; then
    start_phase pytest_signed_identity
    run_pytest signed_identity
fi
check_core_logs() {
    local container_name
    for container_name in api api-b mcp mcp-b; do
        kubectl --context "${kube_context}" logs deployment/umbod-core --container "${container_name}" \
            | python3 "${script_directory}/check_secret_logs.py"
    done
}
if includes_stage signed_identity; then
    start_phase signed_identity_checks
    check_core_logs
fi
if ! includes_stage deferred && ! includes_stage codemode && ! includes_stage installed; then exit 0; fi

core_container_ids() {
    kubectl --context "${kube_context}" get pods \
        -l "app.kubernetes.io/instance=${release_name},app.kubernetes.io/component=core" \
        -o 'jsonpath={.items[0].metadata.uid} {.items[0].status.containerStatuses[*].containerID}'
}
signed_container_ids="$(core_container_ids)"
for exposure in deferred codemode; do
    if ! includes_stage "${exposure}"; then continue; fi
    start_phase "${exposure}_bootstrap"
    bootstrap_signed_identity mappings
    start_phase "${exposure}_pytest"
    run_pytest "${exposure}"
    start_phase "${exposure}_checks"
    current_container_ids="$(core_container_ids)"
    if [[ "${current_container_ids}" != "${signed_container_ids}" ]]; then
        printf 'Core pod or containers replaced during %s tests\n' "${exposure}" >&2
        exit 1
    fi
    check_core_logs
done

upgrade_installed() {
    local generation="$1" version=b
    local kube=(kubectl --context "${kube_context}")
    local options=(--values "${script_directory}/installed-values.yaml" --set "installedConnectors.generation=${generation}")
    if [[ "${generation}" == 1 ]]; then version=a; fi
    if [[ "${generation}" == 3 ]]; then options+=(--set-json 'installedConnectors.packages=[]'); fi
    "${kube[@]}" scale deployment/umbod-core --replicas=0
    "${kube[@]}" wait --for=delete pod --timeout=2m \
        -l "app.kubernetes.io/instance=${release_name},app.kubernetes.io/component=core"
    "${kube[@]}" patch deployment/umbod-core --type=strategic \
        -p '{"spec":{"template":{"spec":{"containers":[{"name":"api-b","$patch":"delete"},{"name":"mcp-b","$patch":"delete"}]}}}}'
    helm --kube-context "${kube_context}" upgrade "${release_name}" "${chart_directory}" \
        "${helm_values[@]}" "${options[@]}" --set-string "core.image.tag=${image_tag}-${version}"
    (cd "${app_directory}/api" && uv run --locked python "${script_directory}/setup_personal_runtime.py" --add-signed-workers)
    local directory
    for directory in greeter mixed; do
        "${kube[@]}" exec -i deployment/umbod-core --container api -- python - "${directory}" \
            < "${script_directory}/read_installed_bundle.py" > "${host_temporary_directory}/${directory}-bundle.json"
    done
}

if includes_stage installed; then
    export UMBOD_TEST_INSTALLED_RECEIPT="${host_temporary_directory}/installed-receipt.json"
    for generation in 1 2 3; do
        start_phase "installed_${generation}_rollout"
        stop_forwards
        export UMBOD_TEST_INSTALLED_GENERATION="${generation}"
        upgrade_installed "${generation}"
        start_signed_forwards
        if [[ "${generation}" == 1 ]]; then bootstrap_signed_identity mappings; fi
        start_phase "installed_${generation}_pytest"
        run_pytest installed
        check_core_logs
    done
fi
