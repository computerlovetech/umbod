#!/usr/bin/env bash
set -euo pipefail

chart=$(cd "$(dirname "$0")/.." && pwd)
workspace=${1:?Provide a directory for rendered manifests}
shared=database.type=postgresql,database.postgresql.dsnSecret.name=external-db
shared+=,config.filesystem.contentBackend=s3,config.filesystem.s3.bucket=shared-files
shared+=,config.profile=local,existingSecret=shared
render=(helm template umbod "$chart" --show-only templates/core-deployment.yaml --set "$shared")

reject() {
  if "${render[@]}" "$@" >/dev/null 2>&1; then
    echo "Unsafe replica configuration accepted: $*" >&2
    exit 1
  fi
}

for count in 2 3; do
  manifest="$workspace/core-replicas-$count.yaml"
  "${render[@]}" --set "deploymentMode=cluster,core.replicaCount=$count" > "$manifest"
  grep -q "^  replicas: $count$" "$manifest"
  grep -q 'type: Recreate' "$manifest"
  grep -q 'emptyDir: {}' "$manifest"
  test "$(grep -c 'key: UMBOD_ROOT_SECRET' "$manifest")" = 2
  test "$(grep -A1 'name: UMBOD_MCP_DOWNSTREAM_DISCOVERY_ENABLED' "$manifest" | grep -c 'value: "false"')" = 2
  grep -A1 'name: UMBOD_MCP_STATELESS_HTTP' "$manifest" | grep -q 'value: "true"'
done

for flag in '' --skip-schema-validation; do
  if [[ -n "$flag" ]] && ! helm template --help | grep -q -- "$flag"; then continue; fi
  for mode in standalone cluster; do
    "${render[@]}" ${flag} --set "deploymentMode=$mode,core.replicaCount=1" >/dev/null
    for count in 0 -1 1.5; do
      reject ${flag} --set "deploymentMode=$mode,core.replicaCount=$count"
    done
  done
  for count in 2 3; do
    reject ${flag} --set "deploymentMode=standalone,core.replicaCount=$count"
  done
  for invalid in config.profile=production existingSecret= ingress.enabled=true persistence.enabled=true \
      config.telemetryAnalytics.enabled=true telemetry.enabled=true,telemetry.bearerTokenSecret.name=test; do
    reject ${flag} --set "deploymentMode=cluster,core.replicaCount=3,$invalid"
  done
done

for key in mcp.env.umbod_mcp_stateless_http mcp.env.UMBOD_MCP_DOWNSTREAM_DISCOVERY_ENABLED \
    api.env.UMBOD_TELEMETRY_ANALYTICS_ENABLED api.env.umbod_root_secret mcp.env.UMBOD_PROFILE; do
  reject --set deploymentMode=cluster,core.replicaCount=3 --set-string "core.$key=other"
done
