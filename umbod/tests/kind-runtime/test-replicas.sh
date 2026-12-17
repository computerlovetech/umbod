#!/usr/bin/env bash
set -euo pipefail

context=${1:?}
release=${2:?}
chart=${3:?}
image=${4:?}
script_directory=$(cd "$(dirname "$0")" && pwd)
kube=(kubectl --context "$context")
postgres=""
objects=""
workspace=$(mktemp -d)
cleanup() {
    rm -rf "$workspace"
    if [[ -n "$objects" ]]; then docker rm -f "$objects" >/dev/null; fi
    if [[ -n "$postgres" ]]; then docker rm -f "$postgres" >/dev/null; fi
}
trap cleanup EXIT

case "$(docker info --format '{{.Architecture}}')" in
    aarch64|arm64) digest=sha256:b5ca2f8161b8fb51c44a035ab7709e77faec74c3eb21580beef11b3a8cc3387c ;;
    x86_64|amd64) digest=sha256:42d1514525b3c60ad77b1347a4f2733c1953016e72424dc5ea7a9d59dc8c45b3 ;;
    *) exit 1 ;;
esac
export POSTGRES_PASSWORD="$(openssl rand -hex 24)"
export MINIO_ROOT_USER=replicatest MINIO_ROOT_PASSWORD="$(openssl rand -hex 24)"
postgres=$(docker run -d --rm --network kind -e POSTGRES_PASSWORD postgres:19)
objects=$(docker run -d --rm --network kind -e MINIO_ROOT_USER -e MINIO_ROOT_PASSWORD \
    "cgr.dev/chainguard/minio@$digest" server /tmp/umbod-s3 --address :5000 --quiet)
ip() { docker inspect -f '{{.NetworkSettings.Networks.kind.IPAddress}}' "$1"; }
endpoint="http://$(ip "$objects"):5000"
printf 'postgresql://postgres:%s@%s/postgres' "$POSTGRES_PASSWORD" "$(ip "$postgres")" | \
    "${kube[@]}" create secret generic replica-db --from-file=UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN=/dev/stdin
printf '{"stringData":{"AWS_ACCESS_KEY_ID":"%s","AWS_SECRET_ACCESS_KEY":"%s"}}' "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" | \
    "${kube[@]}" patch secret umbod-ci --type=merge --patch-file=/dev/stdin
AWS_ACCESS_KEY_ID=$MINIO_ROOT_USER AWS_SECRET_ACCESS_KEY=$MINIO_ROOT_PASSWORD \
    docker run --rm -i --network kind -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY --entrypoint python "$image" \
    - bucket "$endpoint" < "$script_directory/verify_replicas.py"
for attempt in {1..60}; do
    if docker exec "$postgres" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then break; fi
    sleep 1
done
docker exec "$postgres" pg_isready -h 127.0.0.1 -U postgres
openssl rand -hex 24 | tr -d '\n' | "${kube[@]}" create secret generic replica-collector --from-file=UMBOD_OTLP_BEARER_TOKEN=/dev/stdin
helm --kube-context "$context" install "$release" "$chart" -f "$chart/ci/kind-values.yaml" \
    --set-string "core.image.tag=${image##*:}" \
    --set deploymentMode=cluster,core.replicaCount=2,config.telemetryAnalytics.enabled=true \
    --set telemetry.enabled=true,telemetry.bearerTokenSecret.name=replica-collector \
    --set-string core.api.env.UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_ENABLED=true \
    --set-string core.api.env.UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_ALL_SIGNALS=true \
    --set config.publicOrigins.api=https://umbod-runtime.kind.invalid \
    --set database.type=postgresql,database.postgresql.dsnSecret.name=replica-db \
    --set config.filesystem.contentBackend=s3,config.filesystem.s3.bucket=shared-files \
    --set "config.filesystem.s3.endpointUrl=$endpoint,config.filesystem.s3.addressingStyle=path" \
    --wait --timeout 5m
selector="app.kubernetes.io/instance=$release,app.kubernetes.io/component=core"
deployment=$("${kube[@]}" get deployment -l "$selector" -o name)
pods() {
    "${kube[@]}" get pods -l "$selector" -o name
}
verify() {
    local pod=$1
    shift
    "${kube[@]}" exec -i "$pod" -c api -- python - "$@" < "$script_directory/verify_replicas.py"
}
(
    cd "$script_directory/../../api"
    export UMBOD_TEST_KUBE_CONTEXT="$context" UMBOD_TEST_CORE_DEPLOYMENT="${deployment#*/}"
    export UMBOD_TEST_ADMIN_MCP_URL=http://127.0.0.1:8013/mcp
    uv run --locked python "$script_directory/setup_personal_runtime.py" "$workspace"
)
oauth() {
    "${kube[@]}" exec -i "$1" -c api -- python -c "$(< "$script_directory/verify_replica_oauth.py")" "$2"
}
initial=$(pods)
test "$(wc -l <<< "$initial")" -eq 2
first=$(head -1 <<< "$initial")
second=$(tail -1 <<< "$initial")
verify "$first" export-telemetry
verify "$second" read-telemetry
for attempt in {1..30}; do
    projected=$(docker exec "$postgres" psql -U postgres -At -v ON_ERROR_STOP=1 -c "
        SELECT count(*) FROM analytics_logs l
        JOIN analytics_raw_batches r ON l.raw_batch_id = r.id
        JOIN analytics_projection_evidence e ON e.receipt_id = r.id AND e.position = l.raw_record_index
        WHERE l.event_name = 'replica.analytics.check' AND r.projection_state = 'completed'
          AND e.owner_id IS NULL AND e.signal = 'logs'")
    if [[ "$projected" == 1 ]]; then break; fi
    sleep 1
done
test "$projected" = 1
completion=$(verify "$first" begin)
node=$(verify "$second" complete "$completion")
verify "$first" read "$node"
oauth "$first" start > "$workspace/attempt"
"${kube[@]}" delete "$first" --wait=true
oauth "$second" finish < "$workspace/attempt"
verify "$second" read "$node"
"${kube[@]}" rollout status "$deployment" --timeout=5m
replacement=$(pods | grep -Fxv "$second")
test "$replacement" != "$first"
verify "$replacement" read "$node"
verify "$replacement" read-telemetry
oauth "$replacement" replay < "$workspace/attempt"
"${kube[@]}" exec "$replacement" -c api -- umbod migrate status --check
