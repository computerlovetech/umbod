#!/usr/bin/env bash

set -euo pipefail

chart_directory="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
workspace_directory="$(mktemp -d)"
rendered_chart="${workspace_directory}/rendered.yaml"
plugin_free_chart="${workspace_directory}/plugin-free.yaml"
invalid_plugin_values="${workspace_directory}/invalid-plugin-values.yaml"
invalid_plugin_tag_values="${workspace_directory}/invalid-plugin-tag-values.yaml"
invalid_available_without_image_values="${workspace_directory}/invalid-available-without-image-values.yaml"
invalid_blank_connector_values="${workspace_directory}/invalid-blank-connector-values.yaml"
invalid_duplicate_connector_values="${workspace_directory}/invalid-duplicate-connector-values.yaml"
plugin_image_empty_availability_values="${workspace_directory}/plugin-image-empty-availability-values.yaml"

cleanup() {
  rm -rf "${workspace_directory}"
}

trap cleanup EXIT

helm lint --strict "${chart_directory}" -f "${chart_directory}/ci/ci-values.yaml"
helm template umbod "${chart_directory}" -f "${chart_directory}/ci/ci-values.yaml" > "${rendered_chart}"
kubeconform -strict -summary "${rendered_chart}"
python3 "${chart_directory}/scripts/validate-rendered.py" "${rendered_chart}"
helm template umbod "${chart_directory}" -f "${chart_directory}/ci/ci-values.yaml" \
  --set readinessProbe.initialDelaySeconds=0,readinessProbe.periodSeconds=2 > "${workspace_directory}/fast-readiness.yaml"
kubeconform -strict -summary "${workspace_directory}/fast-readiness.yaml"
python3 "${chart_directory}/scripts/validate-rendered.py" "${workspace_directory}/fast-readiness.yaml" "${rendered_chart}"
for setting in initialDelaySeconds=-1 periodSeconds=0 periodSeconds=1.5; do
  if helm template umbod "${chart_directory}" --set "readinessProbe.${setting}" > /dev/null 2> "${workspace_directory}/readiness-error"; then
    printf 'Invalid readiness setting accepted: %s\n' "${setting}" >&2
    exit 1
  fi
  grep -q "readinessProbe.${setting%%=*}" "${workspace_directory}/readiness-error"
done
if helm template umbod "${chart_directory}" --set readinessProbe=null > /dev/null 2> "${workspace_directory}/readiness-error"; then
  printf '%s\n' 'Readiness settings must not be null' >&2
  exit 1
fi
grep -q readinessProbe "${workspace_directory}/readiness-error"
python3 "${chart_directory}/scripts/validate-analytics.py" "${rendered_chart}" false /app/data/analytics.sqlite3
helm template umbod "${chart_directory}" > "${plugin_free_chart}"
grep -Fq 'command: ["umbod", "migrate", "apply"]' "${plugin_free_chart}"
for workload in api mcp; do
  for key in UMBOD_DEPLOYMENT_MODE UMBOD_CONNECTOR_STORE UMBOD_DATA_DIR UMBOD_CONNECTOR_STORE_SQLITE_PATH \
      UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN UMBOD_CONNECTOR_STORE_POSTGRESQL_SCHEMA UMBOD_MCP_MESSAGING_TRANSPORT \
      umbod_connector_store_postgresql_dsn Umbod_Deployment_Mode; do
    if helm template umbod "${chart_directory}" --set-string "core.${workload}.env.${key}=other" >/dev/null 2>&1; then
      echo "Database override ${key} must not bypass migration on ${workload}" >&2
      exit 1
    fi
  done
done
cluster_db=deploymentMode=cluster,database.type=postgresql,database.postgresql.dsnSecret.name=external-db
shared_files=config.filesystem.contentBackend=s3,config.filesystem.s3.bucket=shared-files
for invalid in deploymentMode=unknown deploymentMode=cluster database.type=postgresql \
    "${cluster_db}" "${cluster_db},config.filesystem.contentBackend=s3" "deploymentMode=cluster,${shared_files}" \
    "${cluster_db},${shared_files},core.api.env.UMBOD_FILESYSTEM_CONTENT_BACKEND=local" \
    "${cluster_db},${shared_files},core.mcp.env.umbod_filesystem_s3_bucket=other" \
    "${cluster_db},${shared_files},core.api.env.AWS_ENDPOINT_URL_S3=https://other" \
    "${shared_files},config.filesystem.s3.endpointUrl=https://user:password@other" \
    "${shared_files},config.filesystem.s3.prefix=/invalid" config.filesystem.s3.bucket=unused \
    database.postgresql.dsnSecret.name=pg database.type=postgresql,database.postgresql.dsnSecret.name=pg,database.postgresql.dsnSecret.key= \
    database.type=postgresql,database.postgresql.dsn=unsafe; do
  if helm template umbod "${chart_directory}" --set-string "${invalid}" >/dev/null 2>&1; then
    echo "Unsafe deployment configuration accepted: ${invalid}" >&2
    exit 1
  fi
done
if helm template --help | grep -q -- '--skip-schema-validation'; then
  for invalid in deploymentMode=cluster deploymentMode=cluster,database.type=postgresql \
      "${cluster_db}" "${cluster_db},config.filesystem.contentBackend=s3" \
      core.api.env.UMBOD_CONNECTOR_STORE=sqlite core.mcp.env.UMBOD_DEPLOYMENT_MODE=standalone; do
    if helm template umbod "${chart_directory}" --skip-schema-validation --set-string "${invalid}" >/dev/null 2>&1; then
      echo "Database template guard failed: ${invalid}" >&2
      exit 1
    fi
  done
fi
helm template umbod "${chart_directory}" --is-upgrade --set "${cluster_db},${shared_files}" \
  --set-string 'config.filesystem.s3.prefix=files/$(UMBOD_DEPLOYMENT_MODE)' > "${workspace_directory}/literal-prefix.yaml"
test "$(grep -Fc 'value: "files/$$(UMBOD_DEPLOYMENT_MODE)"' "${workspace_directory}/literal-prefix.yaml")" = 4
pair="${cluster_db},${shared_files},core.replicaCount=2,config.profile=local,existingSecret=shared"
pair_render="${workspace_directory}/pair.yaml"
helm template umbod "${chart_directory}" --set "${pair}" --show-only templates/core-deployment.yaml > "${pair_render}"
kubeconform -strict -summary "${pair_render}"
grep -q '^  replicas: 2$' "${pair_render}"
grep -q 'type: Recreate' "${pair_render}"
grep -q 'emptyDir: {}' "${pair_render}"
test "$(grep -c 'key: UMBOD_ROOT_SECRET' "${pair_render}")" = 2
test "$(grep -A1 'name: UMBOD_MCP_DOWNSTREAM_DISCOVERY_ENABLED' "${pair_render}" | grep -c 'value: "false"')" = 2
grep -A1 'name: UMBOD_MCP_STATELESS_HTTP' "${pair_render}" | grep -q 'value: "true"'
for flag in '' --skip-schema-validation; do
  if [[ -n "${flag}" ]] && ! helm template --help | grep -q -- "${flag}"; then continue; fi
  for invalid in deploymentMode=standalone config.profile=production core.replicaCount=0 core.replicaCount=3 \
      core.replicaCount=1.5 existingSecret= ingress.enabled=true persistence.enabled=true config.telemetryAnalytics.enabled=true \
      telemetry.enabled=true,telemetry.bearerTokenSecret.name=test; do
    if helm template umbod "${chart_directory}" ${flag} --set "${pair},${invalid}" >/dev/null 2>&1; then
      echo "Unsafe replica configuration accepted: ${invalid}" >&2
      exit 1
    fi
  done
done
for key in mcp.env.umbod_mcp_stateless_http mcp.env.UMBOD_MCP_DOWNSTREAM_DISCOVERY_ENABLED \
    api.env.UMBOD_TELEMETRY_ANALYTICS_ENABLED api.env.umbod_root_secret mcp.env.UMBOD_PROFILE; do
  if helm template umbod "${chart_directory}" --set "${pair}" --set-string "core.${key}=other" >/dev/null 2>&1; then
    echo "Replica override accepted: ${key}" >&2
    exit 1
  fi
done
for mode in standalone cluster; do
  pg_render="${workspace_directory}/${mode}-postgresql.yaml"
  helm template umbod "${chart_directory}" --is-upgrade \
    --set "deploymentMode=${mode},database.type=postgresql,database.postgresql.schema=workspace" \
    --set database.postgresql.dsnSecret.name=external-db,database.postgresql.dsnSecret.key=connection \
    --set "${shared_files},config.filesystem.s3.region=eu-west-1,config.filesystem.s3.prefix=tenant/files" \
    --set config.filesystem.s3.endpointUrl=https://objects.example.test,config.filesystem.s3.addressingStyle=path > "${pg_render}"
  test "$(grep -c 'name: UMBOD_FILESYSTEM_CONTENT_BACKEND$' "${pg_render}")" = 4
  test "$(grep -c 'value: s3$' "${pg_render}")" = 4
  for setting in shared-files eu-west-1 tenant/files https://objects.example.test path; do
    test "$(grep -Fc "value: \"${setting}\"" "${pg_render}")" = 4
  done
  kubeconform -strict -summary "${pg_render}"
  test "$(grep -c 'name: UMBOD_DEPLOYMENT_MODE$' "${pg_render}")" = 4
  test "$(grep -c "value: \"${mode}\"" "${pg_render}")" = 4
  test "$(grep -c 'value: "postgresql"' "${pg_render}")" = 4
  test "$(grep -c 'name: "external-db"' "${pg_render}")" = 4
  test "$(grep -c 'key: "connection"' "${pg_render}")" = 4
  test "$(grep -c 'value: "workspace"' "${pg_render}")" = 4
  if grep -Eq '^kind: (StatefulSet|Secret|PersistentVolumeClaim)$|UMBOD_CONNECTOR_STORE_SQLITE_PATH|image: .*postgres' "${pg_render}"; then
    echo "External PostgreSQL must not provision a database or select SQLite" >&2
    exit 1
  fi
done
helm template umbod "${chart_directory}" --is-upgrade > "${workspace_directory}/ephemeral.yaml"
if grep -q 'helm.sh/hook.*pre-upgrade' "${rendered_chart}" "${workspace_directory}/ephemeral.yaml"; then
  echo "Fresh installs and ephemeral upgrades must not depend on a pre-existing claim" >&2
  exit 1
fi
migration_job="${workspace_directory}/migration.yaml"
helm template umbod "${chart_directory}" -f "${chart_directory}/ci/ci-values.yaml" --is-upgrade \
  --set persistence.existingClaim=shared-data --show-only templates/migration-job.yaml > "${migration_job}"
kubeconform -strict -summary "${migration_job}"
grep -q '^kind: Job$' "${migration_job}"
grep -Fq '"helm.sh/hook": pre-upgrade' "${migration_job}"
grep -Fq 'command: ["umbod", "migrate", "apply"]' "${migration_job}"
grep -Fq 'claimName: shared-data' "${migration_job}"
grep -Fq 'key: UMBOD_ROOT_SECRET' "${migration_job}"
test "$(grep -c 'optional: true' "${migration_job}")" = 1
grep -Fq 'automountServiceAccountToken: false' "${migration_job}"
grep -Fq 'image: "ghcr.io/computerlovetech/umbod:ci"' "${migration_job}"
if [[ "$(grep -c 'initialDelaySeconds: 10$' "${plugin_free_chart}")" != 3 || "$(grep -c 'periodSeconds: 10$' "${plugin_free_chart}")" != 3 ]]; then
  printf '%s\n' 'Default API, MCP, and frontend readiness probes must retain their 10s delay and interval' >&2
  exit 1
fi
if grep -q "connector-plugins" "${plugin_free_chart}"; then
  echo "plugin resources must not render without a plugin image" >&2
  exit 1
fi
if grep -q "kind: PersistentVolumeClaim" "${plugin_free_chart}"; then
  echo "default standalone configuration must not render a PVC" >&2
  exit 1
fi
if ! grep -q "emptyDir: {}" "${plugin_free_chart}"; then
  echo "default standalone configuration must use ephemeral storage" >&2
  exit 1
fi
printf '%s\n' 'plugins:' '  image:' '    repository: example.invalid/plugins' > "${invalid_plugin_values}"
if helm lint --strict "${chart_directory}" -f "${invalid_plugin_values}" >/dev/null 2>&1; then
  echo "plugin repository without a tag must fail schema validation" >&2
  exit 1
fi
printf '%s\n' 'plugins:' '  image:' '    tag: invalid' > "${invalid_plugin_tag_values}"
if helm lint --strict "${chart_directory}" -f "${invalid_plugin_tag_values}" >/dev/null 2>&1; then
  echo "plugin tag without a repository must fail schema validation" >&2
  exit 1
fi
printf '%s\n' 'plugins:' '  availableConnectorIds: [test]' > "${invalid_available_without_image_values}"
if helm lint --strict "${chart_directory}" -f "${invalid_available_without_image_values}" >/dev/null 2>&1; then
  echo "available connector IDs without a complete plugin image must fail schema validation" >&2
  exit 1
fi
printf '%s\n' 'plugins:' '  availableConnectorIds: [" "]' > "${invalid_blank_connector_values}"
if helm lint --strict "${chart_directory}" -f "${invalid_blank_connector_values}" >/dev/null 2>&1; then
  echo "blank available connector IDs must fail schema validation" >&2
  exit 1
fi
printf '%s\n' 'plugins:' '  availableConnectorIds: [test, test]' > "${invalid_duplicate_connector_values}"
if helm lint --strict "${chart_directory}" -f "${invalid_duplicate_connector_values}" >/dev/null 2>&1; then
  echo "duplicate available connector IDs must fail schema validation" >&2
  exit 1
fi
printf '%s\n' 'plugins:' '  availableConnectorIds: []' '  image:' '    repository: example.invalid/plugins' '    tag: immutable' > "${plugin_image_empty_availability_values}"
helm lint --strict "${chart_directory}" -f "${plugin_image_empty_availability_values}" >/dev/null
for obsolete_key in bodySizeLimit privateAuthTokenHeader env; do
  printf '%s\n' 'frontend:' "  ${obsolete_key}: obsolete" > "${workspace_directory}/obsolete-frontend.yaml"
  if helm lint --strict "${chart_directory}" -f "${workspace_directory}/obsolete-frontend.yaml" >/dev/null 2>&1; then
    printf '%s\n' "Obsolete frontend setting ${obsolete_key} must fail schema validation" >&2
    exit 1
  fi
done
printf '%s\n' 'frontend:' '  port: 8080' > "${workspace_directory}/invalid-frontend-port.yaml"
if helm lint --strict "${chart_directory}" -f "${workspace_directory}/invalid-frontend-port.yaml" >/dev/null 2>&1; then
  printf '%s\n' 'Static frontend must listen on port 3000' >&2
  exit 1
fi
printf '%s\n' 'ingress:' '  paths:' '    api: /backend' > "${workspace_directory}/invalid-api-path.yaml"
if helm lint --strict "${chart_directory}" -f "${workspace_directory}/invalid-api-path.yaml" >/dev/null 2>&1; then
  printf '%s\n' 'Browser API ingress must retain /api' >&2
  exit 1
fi
helm template umbod "${chart_directory}" --set frontend.apiBaseUrl=https://api.example.invalid/api > "${workspace_directory}/public-api-override.yaml"
if ! grep -q 'value: "https://api.example.invalid/api"' "${workspace_directory}/public-api-override.yaml"; then
  printf '%s\n' 'Public browser API override must render unchanged' >&2
  exit 1
fi
if helm lint --strict "${chart_directory}" --set config.authentication.oidc.issuerUrl=not-a-url >/dev/null 2>&1; then
  printf '%s\n' 'OIDC issuer override must be an HTTPS URL' >&2
  exit 1
fi
helm template umbod "${chart_directory}" --set config.authentication.oidc.issuerUrl=https://issuer.example.invalid/ > "${workspace_directory}/issuer-override.yaml"
grep -q 'value: "https://issuer.example.invalid/"' "${workspace_directory}/issuer-override.yaml"
for invalid_analytics_setting in \
  'enabled: "true"' \
  'sqlitePath: ""' \
  'sqlitePath: null' \
  'sqlitePath: ":memory:"' \
  'sqlitePath: /app/data/:memory:' \
  'sqlitePath: file:/app/data/analytics.sqlite3' \
  'sqlitePath: relative/analytics.sqlite3' \
  'sqlitePath: /outside/analytics.sqlite3' \
  'sqlitePath: /app/data/' \
  'sqlitePath: /app/data//analytics.sqlite3' \
  'sqlitePath: /app/data/../analytics.sqlite3' \
  'sqlitePath: /app/data/./analytics.sqlite3' \
  'sqlitePath: /app/data/umbod.sqlite3' \
  'sqlitePath: /app/data/umbod.sqlite3-wal' \
  'sqlitePath: /app/data/umbod.sqlite3-shm' \
  'sqlitePath: /app/data/umbod.sqlite3-journal' \
  'backend: duckdb'; do
  printf '%s\n' 'config:' '  telemetryAnalytics:' "    ${invalid_analytics_setting}" > "${workspace_directory}/invalid-analytics.yaml"
  if helm lint --strict "${chart_directory}" -f "${workspace_directory}/invalid-analytics.yaml" >/dev/null 2>&1; then
    printf '%s\n' "Unsafe or unsupported analytics setting must fail schema validation: ${invalid_analytics_setting}" >&2
    exit 1
  fi
done
helm template umbod "${chart_directory}" \
  --set config.telemetryAnalytics.enabled=true \
  --set-string config.telemetryAnalytics.sqlitePath=/app/data/analytics/custom.sqlite3 \
  --set persistence.enabled=true > "${workspace_directory}/analytics-enabled.yaml"
python3 "${chart_directory}/scripts/validate-analytics.py" "${workspace_directory}/analytics-enabled.yaml" true /app/data/analytics/custom.sqlite3
kubeconform -strict -summary "${workspace_directory}/analytics-enabled.yaml"
helm template umbod "${chart_directory}" \
  --set core.api.env.UMBOD_TELEMETRY_ANALYTICS_ENABLED=true \
  --set-string core.api.env.UMBOD_TELEMETRY_ANALYTICS_SQLITE_PATH=/app/data/overridden.sqlite3 \
  > "${workspace_directory}/analytics-env-enabled.yaml"
python3 "${chart_directory}/scripts/validate-analytics.py" "${workspace_directory}/analytics-env-enabled.yaml" true /app/data/overridden.sqlite3
helm template umbod "${chart_directory}" \
  --set config.telemetryAnalytics.enabled=true \
  --set core.api.env.UMBOD_TELEMETRY_ANALYTICS_ENABLED=false \
  > "${workspace_directory}/analytics-env-disabled.yaml"
python3 "${chart_directory}/scripts/validate-analytics.py" "${workspace_directory}/analytics-env-disabled.yaml" false /app/data/analytics.sqlite3
python3 "${chart_directory}/scripts/validate-telemetry.py" "${chart_directory}"
python3 "${chart_directory}/scripts/validate-mcp-administrator.py" "${chart_directory}"
python3 "${chart_directory}/scripts/validate-mcp-public-ip.py" "${chart_directory}"
python3 "${chart_directory}/scripts/validate-filesystem-limits.py" "${chart_directory}"
helm package "${chart_directory}" --destination "${workspace_directory}"
