{{- define "umbod.installedConnectors" -}}
{{- $selection := .Values.installedConnectors -}}
{{- $generation := mustToJson $selection.generation -}}
{{- if and (kindIs "float64" $selection.generation) (ge $selection.generation 9007199254740992.0) -}}
{{- fail "Use --set installedConnectors.generation for integers above the exact YAML number range" -}}
{{- end -}}
{{- if or (not (regexMatch "^[1-9][0-9]{0,18}$" $generation)) (and (eq (len $generation) 19) (gt $generation "9223372036854775807")) -}}
{{- fail "installedConnectors.generation must be a positive signed 64-bit integer" -}}
{{- end -}}
{{- $document := mustToJson $selection -}}
{{- if gt (len $document) 65536 -}}
{{- fail "installedConnectors exceeds 64 KiB" -}}
{{- end -}}
{{- $names := dict -}}
{{- $paths := dict -}}
{{- range $package := $selection.packages -}}
{{- $path := lower (clean $package.dist_info) -}}
{{- if or (eq $path "/") (hasKey $paths $path) (hasKey $names $package.name) -}}
{{- fail "installedConnectors requires distinct distribution names and absolute distribution paths" -}}
{{- end -}}
{{- $_ := set $names $package.name true -}}
{{- $_ := set $paths $path true -}}
{{- $directories := dict -}}
{{- range $directory := $package.directories -}}
{{- if hasKey $directories (lower $directory) -}}
{{- fail "installedConnectors directory names must be distinct within each package" -}}
{{- end -}}
{{- $_ := set $directories (lower $directory) true -}}
{{- end -}}
{{- end -}}
{{- $document -}}
{{- end -}}
{{- define "umbod.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- define "umbod.fullname" -}}
{{- if .Values.fullnameOverride }}{{ .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}{{ else }}{{- $name := include "umbod.name" . -}}{{- if contains $name .Release.Name }}{{ .Release.Name | trunc 63 | trimSuffix "-" }}{{ else }}{{ printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}{{ end }}{{ end }}
{{- end }}
{{- define "umbod.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "umbod.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}
{{- define "umbod.selectorLabels" -}}
app.kubernetes.io/name: {{ include "umbod.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}
{{- define "umbod.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}{{ default (include "umbod.fullname" .) .Values.serviceAccount.name }}{{ else }}{{ default "default" .Values.serviceAccount.name }}{{ end }}
{{- end }}
{{- define "umbod.claimName" -}}
{{- default (printf "%s-data" (include "umbod.fullname" .)) .Values.persistence.existingClaim }}
{{- end }}

{{- define "umbod.databaseIdentity" -}}
{{- if eq .Values.database.type "postgresql" -}}
postgresql:{{ .Values.database.postgresql | toJson | sha256sum }}
{{- else -}}
sqlite
{{- end -}}
{{- end }}

{{- define "umbod.contentIdentity" -}}
{{- $files := .Values.config.filesystem -}}
{{- if eq $files.contentBackend "s3" -}}
s3:{{ pick $files.s3 "bucket" "region" "prefix" "endpointUrl" | toJson | sha256sum }}
{{- else -}}
local
{{- end -}}
{{- end }}

{{- define "umbod.contentEnvironment" -}}
{{- $files := .Values.config.filesystem }}
{{- if and (eq .Values.deploymentMode "cluster") (ne $files.contentBackend "s3") }}
{{- fail "Cluster mode requires config.filesystem.contentBackend=s3" }}
{{- end }}
{{- if eq $files.contentBackend "s3" }}
{{- $s3 := $files.s3 }}
{{- if not (regexMatch "^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$" $s3.bucket) }}
{{- fail "S3 storage requires a valid config.filesystem.s3.bucket" }}
{{- end }}
- name: UMBOD_FILESYSTEM_CONTENT_BACKEND
  value: s3
- name: UMBOD_FILESYSTEM_S3_BUCKET
  value: {{ $s3.bucket | quote }}
- name: UMBOD_FILESYSTEM_S3_REGION
  value: {{ required "S3 storage requires a region" $s3.region | replace "$" "$$" | quote }}
- name: UMBOD_FILESYSTEM_S3_ENDPOINT_URL
  value: {{ $s3.endpointUrl | replace "$" "$$" | quote }}
- name: UMBOD_FILESYSTEM_S3_PREFIX
  value: {{ $s3.prefix | replace "$" "$$" | quote }}
- name: UMBOD_FILESYSTEM_S3_ADDRESSING_STYLE
  value: {{ $s3.addressingStyle | quote }}
{{- end }}
{{- end }}

{{- define "umbod.storageEnvironment" -}}
{{- $database := .Values.database }}
{{- $secret := $database.postgresql.dsnSecret }}
{{- if not (has .Values.deploymentMode (list "standalone" "cluster")) }}
{{- fail "deploymentMode must be standalone or cluster" }}
{{- end }}
{{- if not (has $database.type (list "sqlite" "postgresql")) }}
{{- fail "database.type must be sqlite or postgresql" }}
{{- end }}
{{- if and (eq .Values.deploymentMode "cluster") (ne $database.type "postgresql") }}
{{- fail "Cluster mode requires database.type=postgresql" }}
{{- end }}
{{- if and (eq $database.type "sqlite") $secret.name }}
{{- fail "A PostgreSQL DSN Secret requires database.type=postgresql" }}
{{- end }}
- name: UMBOD_DEPLOYMENT_MODE
  value: {{ .Values.deploymentMode | quote }}
- name: UMBOD_DATA_DIR
  value: /app/data
- name: UMBOD_CONNECTOR_STORE
  value: {{ $database.type | quote }}
- name: UMBOD_MCP_MESSAGING_TRANSPORT
  value: sql
{{- if eq $database.type "postgresql" }}
- name: UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN
  valueFrom:
    secretKeyRef:
      name: {{ required "PostgreSQL requires a DSN Secret name" ($secret.name | trim) | quote }}
      key: {{ required "PostgreSQL requires a DSN Secret key" ($secret.key | trim) | quote }}
- name: UMBOD_CONNECTOR_STORE_POSTGRESQL_SCHEMA
  value: {{ required "PostgreSQL requires a schema" ($database.postgresql.schema | trim) | quote }}
{{- end }}
{{- include "umbod.contentEnvironment" . }}
{{- end }}

{{- define "umbod.databaseMigration" -}}
- name: migrate-database
  image: "{{ .Values.core.image.repository }}:{{ .Values.core.image.tag }}"
  imagePullPolicy: {{ .Values.core.image.pullPolicy }}
  command: ["umbod", "migrate", "apply"]
  securityContext:
    allowPrivilegeEscalation: false
    capabilities:
      drop: ["ALL"]
  resources:
    {{- toYaml .Values.core.api.resources | nindent 4 }}
  env:
    {{- include "umbod.storageEnvironment" . | nindent 4 }}
    {{- if eq .Values.database.type "sqlite" }}
    {{- with .Values.existingSecret }}
    - name: UMBOD_ROOT_SECRET
      valueFrom:
        secretKeyRef:
          name: {{ . | quote }}
          key: UMBOD_ROOT_SECRET
    - name: UMBOD_CONNECTOR_STORE_SQLITE_PATH
      valueFrom:
        secretKeyRef:
          name: {{ . | quote }}
          key: UMBOD_CONNECTOR_STORE_SQLITE_PATH
          optional: true
    {{- end }}
  volumeMounts:
    - name: data
      mountPath: /app/data
    {{- end }}
{{- end }}
