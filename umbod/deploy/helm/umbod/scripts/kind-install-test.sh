#!/usr/bin/env bash

set -Eeuo pipefail

script_directory="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
app_directory="$(cd "${script_directory}/../../../.." && pwd)"
repository_directory="$(cd "${app_directory}/.." && pwd)"
chart_directory="${app_directory}/deploy/helm/umbod"
cluster_name="${UMBOD_KIND_CLUSTER_NAME:-umbod-ci}"
node_image="${UMBOD_KIND_NODE_IMAGE:-kindest/node:v1.32.2}"
release_name="${UMBOD_HELM_RELEASE_NAME:-umbod}"
core_image="ghcr.io/computerlovetech/umbod:ci"
frontend_image="ghcr.io/computerlovetech/umbod-frontend:ci"
core_image_archive=""
frontend_image_archive=""
cluster_created=false
replica_test=false
kube_context="kind-${cluster_name}"

usage() {
    printf '%s\n' "Usage: $0 [--replica-test] [--core-image-archive PATH --frontend-image-archive PATH]"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --core-image-archive)
            core_image_archive="${2:?Missing core image archive path}"
            shift 2
            ;;
        --frontend-image-archive)
            frontend_image_archive="${2:?Missing frontend image archive path}"
            shift 2
            ;;
        --replica-test)
            replica_test=true
            shift
            ;;
        --help)
            usage
            exit 0
            ;;
        *)
            usage >&2
            exit 2
            ;;
    esac
done

if [[ "$replica_test" == true && "${UMBOD_KIND_KEEP_CLUSTER:-false}" == true ]]; then
    echo "Replica tests require disposable storage and cannot retain the cluster." >&2
    exit 2
fi

archive_count=0
for image_archive in "${core_image_archive}" "${frontend_image_archive}"; do
    if [[ -n "${image_archive}" ]]; then
        archive_count=$((archive_count + 1))
    fi
done
if [[ ${archive_count} -ne 0 && ${archive_count} -ne 2 ]]; then
    printf '%s\n' "Both image archives must be supplied together." >&2
    exit 2
fi

for command_name in docker helm kind kubectl python3; do
    if ! command -v "${command_name}" >/dev/null 2>&1; then
        printf '%s\n' "Required command not found: ${command_name}" >&2
        exit 1
    fi
done

docker info >/dev/null

if kind get clusters | grep -Fxq "${cluster_name}"; then
    printf '%s\n' "Kind cluster already exists: ${cluster_name}" >&2
    exit 1
fi

collect_diagnostics() {
    helm --kube-context "${kube_context}" status "${release_name}" || true
    kubectl --context "${kube_context}" get pods,deployments,services,persistentvolumeclaims -o wide || true
    kubectl --context "${kube_context}" get events --sort-by=.lastTimestamp || true
    kubectl --context "${kube_context}" describe pods || true
    kubectl --context "${kube_context}" logs --all-containers --prefix --tail=-1 -l "app.kubernetes.io/instance=${release_name}" || true
}

finish() {
    exit_status=$?
    if [[ "${cluster_created}" == "true" && ${exit_status} -ne 0 ]]; then
        collect_diagnostics
    fi
    if [[ "${cluster_created}" == "true" && "${UMBOD_KIND_KEEP_CLUSTER:-false}" != "true" ]]; then
        kind delete cluster --name "${cluster_name}" || true
    fi
    exit "${exit_status}"
}

trap finish EXIT

if [[ "$replica_test" == true && -z "$core_image_archive" ]]; then
    core_image="ghcr.io/computerlovetech/umbod:replicas-${cluster_name}"
fi

if [[ -n "${core_image_archive}" ]]; then
    docker load --input "${core_image_archive}"
    docker load --input "${frontend_image_archive}"
else
    docker build --tag "${core_image}" --file "${app_directory}/api/Dockerfile" "${repository_directory}"
    docker build --tag "${frontend_image}" "${app_directory}/frontend"
fi

kind create cluster --name "${cluster_name}" --image "${node_image}" --wait 2m
cluster_created=true
kind load docker-image --name "${cluster_name}" "${core_image}" "${frontend_image}"

kubectl --context "${kube_context}" create secret generic umbod-ci \
    --from-literal="UMBOD_ROOT_SECRET=$(python3 -c 'import secrets; import sys; sys.stdout.write(secrets.token_urlsafe(48))')" \
    --from-literal=UMBOD_MCP_TEST_BEARER_TOKEN=eyJhbGciOiJub25lIiwidHlwIjoiSldUIn0.eyJzdWIiOiJraW5kLWNpIiwiZW1haWwiOiJraW5kLWNpQGV4YW1wbGUuaW52YWxpZCIsImdyb3VwcyI6WyJhZG1pbiJdfQ.

if [[ "${replica_test}" == true ]]; then
    bash "${app_directory}/tests/kind-runtime/test-replicas.sh" "${kube_context}" "${release_name}" "${chart_directory}" "${core_image}"
    exit 0
fi

helm --kube-context "${kube_context}" install "${release_name}" "${chart_directory}" \
    --values "${chart_directory}/ci/kind-values.yaml" \
    --set persistence.enabled=true \
    --wait \
    --timeout 5m

core_pod="$(kubectl --context "${kube_context}" get pods \
    --selector "app.kubernetes.io/instance=${release_name},app.kubernetes.io/component=core" \
    --output jsonpath='{.items[0].metadata.name}')"
for worker in api mcp; do
    kubectl --context "${kube_context}" exec "${core_pod}" --container "${worker}" -- python -c '
import os
from pathlib import Path

assert "UMBOD_INSTALLED_CONNECTORS" not in os.environ
assert "PYTHONPATH" not in os.environ
assert not Path("/opt/umbod-connectors").exists()
'
done
kubectl --context "${kube_context}" exec "${core_pod}" --container api -- python -c '
import os
import sqlite3
from pathlib import Path

assert os.environ["UMBOD_TELEMETRY_ANALYTICS_ENABLED"] == "true"
analytics_path = Path(os.environ["UMBOD_TELEMETRY_ANALYTICS_SQLITE_PATH"])
application_path = Path(os.environ["UMBOD_DATA_DIR"]) / "umbod.sqlite3"
assert analytics_path == Path("/app/data/analytics.sqlite3")
assert analytics_path.is_file() and application_path.is_file()
assert not analytics_path.samefile(application_path)
with sqlite3.connect(analytics_path.as_uri() + "?mode=ro", uri=True) as connection:
    assert connection.execute("SELECT name FROM sqlite_master WHERE name = ?", ("analytics_logs",)).fetchall() == [("analytics_logs",)]
with sqlite3.connect(application_path.as_uri() + "?mode=ro", uri=True) as connection:
    assert connection.execute("SELECT name FROM sqlite_master WHERE name = ?", ("analytics_logs",)).fetchall() == []
'
helm --kube-context "${kube_context}" test "${release_name}" --logs --timeout 2m
kubectl --context "${kube_context}" exec -i "${core_pod}" --container api -- python - http://127.0.0.1:8000 disabled < "${script_directory}/verify-otlp.py"
kube=(kubectl --context "${kube_context}")
upgrade=(helm --kube-context "${kube_context}" upgrade "${release_name}" "${chart_directory}" --values "${chart_directory}/ci/kind-values.yaml" --set persistence.enabled=true)
"${kube[@]}" logs "${core_pod}" -c migrate-database | grep -q 'applied 2 sqlite_filesystem_parent_name'
if "${upgrade[@]}" --timeout 1m; then
    echo "Upgrade accepted a running SQLite writer" >&2
    exit 1
fi
"${kube[@]}" scale deployment/"${release_name}-core" --replicas=0
"${kube[@]}" wait --for=delete "pod/${core_pod}" --timeout=2m
if output="$("${upgrade[@]}" --set fullnameOverride=renamed,persistence.enabled=false --timeout 1m 2>&1)"; then
    echo "Upgrade bypassed storage validation by renaming the core" >&2
    exit 1
fi
grep -q 'Cannot verify the previous core Deployment' <<< "${output}"
if output="$("${upgrade[@]}" --set deploymentMode=cluster,database.type=postgresql,database.postgresql.dsnSecret.name=external-db,config.filesystem.contentBackend=s3,config.filesystem.s3.bucket=shared-files --timeout 1m 2>&1)"; then
    echo "Upgrade accepted a database switch without data migration" >&2
    exit 1
fi
grep -q 'Cannot switch application databases' <<< "${output}"
for setting in persistence.enabled=false persistence.existingClaim=other-data "persistence.existingClaim=${release_name}-data"; do
    if output="$("${upgrade[@]}" --set "${setting}" --timeout 1m 2>&1)"; then
        echo "Upgrade accepted a storage change: ${setting}" >&2
        exit 1
    fi
    grep -q 'Cannot disable or replace persistent SQLite storage' <<< "${output}"
done
fixture() {
    "${kube[@]}" run migration-fixture --restart=Never --image="${core_image}" --image-pull-policy=Never \
        --overrides="{\"spec\":{\"automountServiceAccountToken\":false,\"containers\":[{\"name\":\"migration-fixture\",\"volumeMounts\":[{\"name\":\"data\",\"mountPath\":\"/app/data\"}]}],\"volumes\":[{\"name\":\"data\",\"persistentVolumeClaim\":{\"claimName\":\"${release_name}-data\"}}]}}" \
        --override-type=strategic --rm -i --command -- python -c "$1"
}
fixture 'import sqlite3
with sqlite3.connect("/app/data/umbod.sqlite3") as db:
    db.execute("INSERT INTO __umbod_migrations(version,name) SELECT MAX(version) + 1, ? FROM __umbod_migrations", ("future",))
    db.execute("INSERT INTO messaging_checkpoints VALUES (?, 42)", ("upgrade-test",))'
if "${upgrade[@]}" --timeout 2m; then
    echo "Upgrade accepted a newer database" >&2
    exit 1
fi
"${kube[@]}" logs "job/${release_name}-migrate" | grep -q "migration history"
test "$("${kube[@]}" get deployment "${release_name}-core" -o jsonpath='{.spec.replicas}')" = 0
fixture 'import sqlite3
from umbod.infrastructure.persistence.migrations.sdk_connectors import SDK_TABLES
from umbod.infrastructure.persistence.sqlite.baseline import CREATE_CAPABILITY_DESCRIPTION_OVERRIDES
with sqlite3.connect("/app/data/umbod.sqlite3") as db:
    assert db.execute("SELECT name FROM __umbod_migrations ORDER BY version DESC LIMIT 1").fetchone() == ("future",)
    assert db.execute("SELECT COUNT(*) FROM connector_capability_description_overrides").fetchone() == (0,)
    db.execute("DELETE FROM __umbod_migrations WHERE version > 9")
    for previous, current in SDK_TABLES.items():
        db.execute(f"ALTER TABLE {current} RENAME TO {previous}")
    db.execute("DROP TABLE connector_capability_description_overrides")
    db.execute(CREATE_CAPABILITY_DESCRIPTION_OVERRIDES)
    db.execute("INSERT INTO portable_connector_shared_drafts VALUES (?)", ("8c45b1a3-71a5-40d1-a503-4ed1ca09846a",))'
helm --kube-context "${kube_context}" upgrade "${release_name}" "${chart_directory}" \
    --values "${chart_directory}/ci/kind-values.yaml" \
    --set telemetry.enabled=true \
    --set telemetry.port=14318 \
    --set telemetry.servicePort=14319 \
    --set config.authorization.adminMembershipClaim=groups \
    --set persistence.enabled=true \
    --wait --timeout 5m
core_pod="$(kubectl --context "${kube_context}" get pods \
    --selector "app.kubernetes.io/instance=${release_name},app.kubernetes.io/component=core" \
    --output jsonpath='{.items[0].metadata.name}')"
"${kube[@]}" logs "${core_pod}" -c migrate-database | grep -q 'sqlite: applied=0'
"${kube[@]}" exec "${core_pod}" -c api -- umbod migrate status --check
"${kube[@]}" exec "${core_pod}" -c api -- python -c 'import sqlite3
with sqlite3.connect("file:/app/data/umbod.sqlite3?mode=ro", uri=True) as db:
    assert db.execute("SELECT sequence FROM messaging_checkpoints WHERE consumer_id=?", ("upgrade-test",)).fetchone() == (42,)
    assert db.execute("SELECT 1 FROM sdk_connector_shared_drafts WHERE draft_id=?", ("8c45b1a3-71a5-40d1-a503-4ed1ca09846a",)).fetchone() == (1,)'
collector_url="http://${release_name}-telemetry:14319"
kubectl --context "${kube_context}" exec -i "${core_pod}" --container api -- python - http://127.0.0.1:8000 "${collector_url}" < "${script_directory}/verify-otlp.py"
kubectl --context "${kube_context}" exec "${core_pod}" --container api -- python -c 'from pathlib import Path; Path("/app/data/cohost-marker").touch()'
kubectl --context "${kube_context}" delete pod "${core_pod}" --wait=true
kubectl --context "${kube_context}" rollout status deployment "${release_name}-core" --timeout=3m
core_pod="$(kubectl --context "${kube_context}" get pods \
    --selector "app.kubernetes.io/instance=${release_name},app.kubernetes.io/component=core" \
    --output jsonpath='{.items[0].metadata.name}')"
kubectl --context "${kube_context}" exec "${core_pod}" --container api -- python -c 'from pathlib import Path; assert Path("/app/data/cohost-marker").is_file()'
kubectl --context "${kube_context}" exec -i "${core_pod}" --container api -- python - http://127.0.0.1:8000 "${collector_url}" < "${script_directory}/verify-otlp.py"
