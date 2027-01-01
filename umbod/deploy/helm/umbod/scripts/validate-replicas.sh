#!/usr/bin/env bash
set -euo pipefail

chart=$(cd "$(dirname "$0")/.." && pwd)
workspace=${1:?Provide a directory for rendered manifests}
shared=database.type=postgresql,database.postgresql.dsnSecret.name=external-db
shared+=,config.filesystem.contentBackend=s3,config.filesystem.s3.bucket=shared-files
shared+=,config.profile=local,config.authentication.mode=auto,existingSecret=shared
render=(helm template umbod "$chart" --show-only templates/core-deployment.yaml --set "$shared")

reject() {
  if "${render[@]}" "$@" >/dev/null 2>&1; then
    echo "Unsafe replica configuration accepted: $*" >&2
    exit 1
  fi
}

check_transport() {
  local manifest=$1 expected=$2
  test "$(grep -c 'name: FASTMCP_STATELESS_HTTP$' "$manifest")" = 1
  grep -A1 'name: FASTMCP_STATELESS_HTTP$' "$manifest" | grep -q "value: \"$expected\""
}

for count in 2 3; do
  manifest="$workspace/core-replicas-$count.yaml"
  "${render[@]}" --set "deploymentMode=cluster,core.replicaCount=$count" > "$manifest"
  grep -q "^  replicas: $count$" "$manifest"
  check_transport "$manifest" true
  grep -q 'type: Recreate' "$manifest"
  grep -q 'emptyDir: {}' "$manifest"
  test "$(grep -c 'key: UMBOD_ROOT_SECRET' "$manifest")" = 3
  test "$(grep -c 'name: UMBOD_PROFILE$' "$manifest")" = 3
  ! grep -q 'name: UMBOD_AUTH$' "$manifest" || exit 1
  test "$(grep -A1 'name: UMBOD_MCP_DOWNSTREAM_DISCOVERY_ENABLED' "$manifest" | grep -c 'value: "false"')" = 2
done

replicas=deploymentMode=cluster,core.replicaCount=2
analytics=config.telemetryAnalytics.enabled=true
collector=telemetry.enabled=true
archive=core.api.env.UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_ENABLED
signals=core.api.env.UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_ALL_SIGNALS
manifest="$workspace/core-replicas-analytics.yaml"
"${render[@]}" --set "$replicas,$analytics" > "$manifest"
grep -A1 'name: UMBOD_TELEMETRY_ANALYTICS_ENABLED$' "$manifest" | grep -q 'value: "true"'
grep -A1 'name: UMBOD_OTLP_ENABLED$' "$manifest" | grep -q 'value: "false"'
if grep -q 'UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_' "$manifest"; then exit 1; fi
manifest="$workspace/core-replicas-collector.yaml"
"${render[@]}" --set "$replicas,$analytics,$collector,$archive=true" --set-string "$signals=true" > "$manifest"
grep -A1 'name: UMBOD_OTLP_ALLOW_UNAUTHENTICATED$' "$manifest" | grep -q 'value: "false"'
for setting in UMBOD_OTLP_ENABLED "${archive##*.}" "${signals##*.}"; do
  test "$(grep -c "name: $setting$" "$manifest")" = 1
  grep -A1 "name: $setting$" "$manifest" | grep -q 'value: "true"'
done

for flag in '' --skip-schema-validation; do
  if [[ -n "$flag" ]] && ! helm template --help | grep -q -- "$flag"; then continue; fi
  for mode in standalone cluster; do
    manifest="$workspace/core-$mode-single.yaml"
    "${render[@]}" ${flag} --set "deploymentMode=$mode,core.replicaCount=1" > "$manifest"
    check_transport "$manifest" false
    for count in 0 -1 1.5; do
      reject ${flag} --set "deploymentMode=$mode,core.replicaCount=$count"
    done
  done
  for count in 2 3; do
    reject ${flag} --set "deploymentMode=standalone,core.replicaCount=$count"
  done
  for key in mcp.env.FASTMCP_STATELESS_HTTP mcp.env.fastmcp_stateless_http api.env.FASTMCP_STATELESS_HTTP; do
    reject ${flag} --set deploymentMode=standalone,core.replicaCount=1 --set-string "core.$key=true"
    reject ${flag} --set deploymentMode=cluster,core.replicaCount=2 --set-string "core.$key=false"
  done
  reject ${flag} --set "$replicas,$collector,$archive=true,$signals=true"
  for key in UMBOD_OTLP_ALLOW_UNAUTHENTICATED umbod_otlp_allow_unauthenticated; do
    reject ${flag} --set "$replicas,$collector,$analytics,$archive=true,$signals=true,core.api.env.$key=true"
  done
  for consent in "$archive=true" "$signals=true" "$archive=true,$signals=false" "$archive=false,$signals=true" \
      "$archive=1,$signals=true" "$archive=true,$signals=yes" \
      "$archive=true,$signals=true,core.api.env.umbod_telemetry_analytics_raw_archive_enabled=false"; do
    reject ${flag} --set "$replicas,$collector,$analytics,$consent"
  done
  for invalid in config.profile=production existingSecret= ingress.enabled=true persistence.enabled=true; do
    reject ${flag} --set "deploymentMode=cluster,core.replicaCount=3,$invalid"
  done
done

for key in mcp.env.UMBOD_MCP_DOWNSTREAM_DISCOVERY_ENABLED \
    api.env.UMBOD_TELEMETRY_ANALYTICS_ENABLED api.env.umbod_root_secret mcp.env.UMBOD_PROFILE; do
  reject --set deploymentMode=cluster,core.replicaCount=3 --set-string "core.$key=other"
done
