---
type: Software Module
title: Umbod Helm chart
description: Kubernetes workloads, private listeners, networking, storage, and chart verification.
---

# Umbod Helm chart

**Module responsibility:** Kubernetes deployment definition for the Umbod API, MCP server, frontend, networking, storage, and runtime configuration.

**Read when working with:** Kubernetes resources, chart values or schema, deployment security, ingress, persistence, or Helm validation.

## Submodules

### `templates/`

**Read when working with:** Rendered Kubernetes workloads, services, ingress, storage, service accounts, or chart tests.

### `ci/`

**Read when working with:** Values used to render and validate the chart in CI.

### `scripts/`

**Read when working with:** Automated chart validation or rendered-resource invariants.

- [Administrator MCP deployment](../../../docs/self-host/operate.md#administrator-mcp) — Forward the private listener or configure shared hosting and callback URLs with Helm.
- [Administrator listener Service](templates/mcp-administrator.yaml) — Private ClusterIP networking enabled only for separate, enabled administrator hosting.
- [Administrator render validation](scripts/validate-mcp-administrator.py) — Hosting matrix, MCP ownership, ingress exclusion, and negative settings checks.
- [Collector resources](templates/telemetry.yaml) — Optional private OTLP Service targeting the API container's collector listener.
- [Collector render validation](scripts/validate-telemetry.py) — Enabled/default/custom-port topology and negative values checks.
- [Live OTLP verification](scripts/verify-otlp.py) — Public ingestion exclusion, private collector authentication and shared analytics assertions.

## Release policy

Canonical `umbod-v` tag pushes publish the SDK and standalone app, then all three images, then this chart at one synchronized version. Stable three-component versions and `-beta.N` prereleases without leading zeros are accepted; the SDK uses PEP 440 beta spelling. The tag commit must be on `main` with successful exact-commit main-push CI. Chart version, appVersion, and core/frontend image tags are stamped together. Exact registry collisions stop publication; chart-only releases are not supported. Desktop releases remain independent.

## Deployment model

Use this chart for integration environments and [Production installations](../../../docs/self-host/install.md). It runs API and MCP together in each Pod of a `Recreate` Deployment. Both containers share the same application database and data directory at `/app/data`. The frontend runs in a separate Deployment.

## Storage limitation

Standalone mode (the default) accepts SQLite or external PostgreSQL. Cluster mode requires both `database.type: postgresql` and `config.filesystem.contentBackend: s3` with a valid `config.filesystem.s3.bucket`. Both modes default to one core replica. Cluster mode enforces shared storage, not high availability.

Standalone requires exactly one core replica. Cluster mode accepts any positive integer for `core.replicaCount`. Counts above one are for isolated tests only and require `config.profile=local` and an `existingSecret` containing the shared `UMBOD_ROOT_SECRET`. Keep ingress and persistence disabled. Analytics can be enabled independently of collection. Each Pod gets its own scratch directory. The chart disables periodic downstream discovery. Personal connector sign-in uses database-backed attempts and does not require sticky sessions. The optional in-memory shared connector sign-in host is not enabled by this chart. Do not expose this profile publicly, use file-backed connector credentials, or scale with kubectl to bypass these checks. Use disposable storage, not a production database or bucket. Upgrades still require stopping all writers.

Helm sets `FASTMCP_STATELESS_HTTP` from `core.replicaCount` and rejects overrides in `core.api.env` and `core.mcp.env`. One replica uses FastMCP’s default session handling. With multiple replicas, the chart forces stateless HTTP so any worker can handle the next request without session affinity. Legacy clients must then refresh lists explicitly. Modern clients can use [change subscriptions](../../../docs/reference/built-in-tools.md#receiving-list-changes) at any replica count.

Set `database.postgresql.dsnSecret.name` to an existing Secret in the release namespace. Its key defaults to `UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN`; override it with `database.postgresql.dsnSecret.key`. Set `database.postgresql.schema` to the provisioned schema (default `public`). Keep credentials out of values. The Job, init container, API and MCP share this configuration. In cluster mode, analytics automatically uses the same PostgreSQL DSN and schema. No separate analytics credentials or volume are needed.

Use [shared S3 settings](../../../docs/self-host/s3.md) for both services. The migration containers receive the same non-secret bucket settings for configuration validation. Supply AWS credentials through workload identity or the backend Secret, not chart values. The chart provisions neither the bucket nor PostgreSQL.

To switch modes, keep the same PostgreSQL Secret reference, schema and S3 location and follow the upgrade procedure below. Changing the Secret contents can redirect the deployment; rotate credentials without changing the database. The chart rejects in-place database changes and changes to a configured shared bucket, region, endpoint or prefix. For local files, complete the offline copy and configure S3 in standalone mode before switching. The chart applies supported forward database revisions; it cannot downgrade a database. The chart does not install PostgreSQL or an authentication proxy.

## Install

Configure immutable image tags and any environment-specific origins in a values file, then install:

```sh
helm upgrade --install umbod ./deploy/helm/umbod -f values.local.yaml
```

### Database upgrades

Use a core image containing `umbod migrate apply`. The `migrate-database` init container runs before API or MCP on every Pod start, including new claims and ephemeral installs. It uses the same data volume and core image without importing the full backend Secret. When configured, `existingSecret` must provide `UMBOD_ROOT_SECRET` before migration can start. The optional `UMBOD_CONNECTOR_STORE_SQLITE_PATH` key in `existingSecret` selects the same SQLite file as the servers; keep it under `/app/data`. Per-container overrides for the store, data directory and SQLite path are rejected.

For PostgreSQL and persistent SQLite upgrades, [stop the core and back up storage](../../../docs/self-host/operate.md#back-up-and-upgrade) before running Helm. Keep the release fullname unchanged. The Helm caller needs to read and list Deployments, read claims, list Pods and manage Jobs. A pre-upgrade Job connects to external PostgreSQL or mounts the existing SQLite claim, and blocks the rollout until migration succeeds. When enabling SQLite persistence with a new chart-managed claim, only the init container runs. The target service account, image pull secrets and any external claim must already exist for the hook. Do not share the claim with other writers. The chart rejects upgrades that disable persistence or switch the existing claim.

Successful Jobs are deleted. Failed Jobs remain for inspection until the next attempt. Helm rollback cannot undo a committed migration.

### Images

The default repositories are configurable placeholders in `values.yaml`. Override `core.image` and `frontend.image` for published images used by your environment. The API and MCP containers use the same core image with different CLI commands.

## Installed connectors

The default core image requires no connector packages. To deliver installed connectors, use a trusted derived `core.image` containing only the additional validated wheel data, outside Python import paths. [Build and validate against the target runtime](https://umbod.ai/docs/extend/build-a-connector/#build-a-wheel) before installation or upgrade. No installer, package entry point or connector image runs in the Pod.

Set the optional `installedConnectors` object once. Use a positive integer `generation` and a `packages` list of unique canonical distribution names (`name`), absolute metadata paths (`dist_info`) and explicit declared source directories (`directories`). API and MCP receive identical `UMBOD_INSTALLED_CONNECTORS` JSON and roll together on changes. Never supply selection in a Secret or per-worker environment. Migrations do not depend on selection.

Omission skips reconciliation. Increase the generation for any change, including rollback. An empty package list at a higher generation withdraws all installed connectors without deleting history. A failed replacement leaves the verified active revision in place. Delivery does not publish, activate, approve changes or grant access. See [delivery and upgrade procedures](https://umbod.ai/docs/self-host/operate/#deliver-installed-sdk-connectors).

## Runtime configuration

Sensitive configuration is never rendered by this chart. Create a Secret separately and set `existingSecret`; only API and MCP consume it with `envFrom`. The static frontend never receives this Secret. Keep a persistent `UMBOD_ROOT_SECRET` in the Secret. Auth0 also requires `UMBOD_OIDC_CLIENT_SECRET`; Entra requires `UMBOD_OIDC_TENANT_ID`. Migrations read only the required keys and the optional SQLite path, not the entire Secret.

- [Production defaults](values.yaml) — `config.profile=production` requires `config.authentication.mode` of `auth0` (default), `entra` or `google`.
- [Isolated Local integration](ci/kind-values.yaml) — Replace `mode: dev` with `config.profile=local` and `config.authentication.mode=auto`. Keep simulated services private.
- [Identity selection](templates/_helpers.tpl) — Chart-only `auto` omits `UMBOD_AUTH` for migrations, API and MCP. Never set profile or auth in the Secret or worker overrides.
- [Validation](values.schema.json) — Local also accepts explicit OIDC or `none`. Neither selects simulation. Profile and deployment mode are independent.

Set non-secret runtime configuration through the typed `config` values. Set `config.features.mcp.administratorEnabled` to `false` to prevent the privileged MCP administrator tools from being registered while leaving ordinary MCP tools available. `core.api.env` and `core.mcp.env` override backend settings. Always use immutable image tags; do not use floating tags.

MCP providers default to Direct mode. Umbod persists [provider exposure policies](../../../docs/reference/built-in-tools.md#connector-discovery-and-execution) at runtime. Changes take effect without a Helm upgrade or pod restart.

The frontend is static output served by non-root nginx on port 3000; Bun is used only to build the image. At startup, jq generates `/app-config.json` containing only `apiBaseUrl` and `mcpBaseUrl`, from `PUBLIC_API_BASE_URL` and `PUBLIC_MCP_BASE_URL`. `frontend.apiBaseUrl` defaults to same-origin `/api`; `config.publicOrigins.mcp` supplies the browser MCP URL. The browser API base must be publicly reachable, never an internal Service hostname. `config.publicOrigins.site`, `.api`, and `.mcp` remain backend public-origin settings. The frontend health endpoint is static and does not contact Python. Deep links use `200.html`; missing `/_app/` assets return 404, immutable assets use long-lived caching, and shell/config responses use no-store. See [static runtime](../../../frontend/deployment/README.md).

Migration: remove `frontend.bodySizeLimit`, `frontend.privateAuthTokenHeader`, and `frontend.env` from existing values files; schema validation now rejects them. Node `PORT`, `ORIGIN`, private API/auth headers, and body-size-limit variables no longer apply. The frontend container port is fixed at 3000; its Service port remains configurable. API request limits and authentication belong to Python and the external gateway.

The default standalone configuration uses an ephemeral `emptyDir` volume for SQLite, so data is lost when the core Pod is replaced. Set `persistence.enabled=true` to create a 1 Gi ReadWriteOnce claim. Configure `persistence.size`, `persistence.storageClass`, and `persistence.accessModes` as needed, or select an existing ReadWriteOnce claim with `persistence.existingClaim`.

Configure analytics through `config.telemetryAnalytics.enabled` (default `false`) and `config.telemetryAnalytics.sqlitePath` (default `/app/data/analytics.sqlite3`). Only the API container receives these settings. In standalone mode, analytics uses a separate SQLite file on the mounted data volume and is ephemeral unless persistence is enabled. Cluster mode ignores the SQLite path and shares analytics across Pods through PostgreSQL. The schema requires a canonical file beneath `/app/data` and rejects the default application database and its sidecars. With multiple replicas the chart reserves analytics enablement; use the typed setting rather than an environment override. Enabling analytics does not enable the OTLP receiver or supply credentials. See [analytics backend configuration](../../../docs/self-host/telemetry.md) for collection prerequisites and storage boundaries.

## Tool exposure

- [`config.toolExposure.defaultMode`](values.schema.json) — Sets `UMBOD_TOOL_EXPOSURE_DEFAULT_MODE` for API and MCP to `direct` (default), `deferred`, or `code_mode`. Per-container overrides are rejected.

## Networking

- [`config.mcp.requirePublicIp`](values.schema.json) — Defaults to `false`, allowing private hosts for endpoint checks and Personal OAuth and tool calls. Set to `true` to require public IPs. Shared execution is unchanged.

ClusterIP Services expose API, public MCP, administrator MCP, and frontend internally by default. Administrator MCP is private and can be disabled or moved to shared hosting. With the `umbod` release name, they are `umbod-api`, `umbod-mcp`, `umbod-mcp-administrator`, and `umbod-frontend`. Other release names prefix the chart name unless they already contain it; `fullnameOverride` replaces that prefix. Workload Pods disable Kubernetes service-link environment variables to prevent Service names such as `umbod-mcp` from colliding with application port settings. The optional `networking.k8s.io/v1` Ingress is disabled by default. Set `ingress.enabled`, `ingress.className`, `ingress.host`, path values, annotations, and TLS entries for the target cluster. The Ingress routes RFC 9728 protected-resource discovery and the MCP OAuth authorization endpoints directly to the MCP Service. The `/api` path is fixed and routes directly to Python's authenticated browser aliases without stripping the prefix, never to the SPA fallback. Do not add rewrite/strip-prefix annotations. The chart does not install an authentication proxy: configure an external gateway with route-specific website session authentication and nonredirecting API 401 responses. Do not blanket-apply website authentication or rewrites to MCP OAuth/discovery using the shared ingress annotations. Backend issuer/audience validation must remain enabled for direct bearer clients at the exposed public API origin. Set `config.authentication.oidc.issuerUrl` when the issuer cannot be derived from an Auth0 domain; production Entra and Google configurations require this explicit issuer. Set `config.authentication.oidc.audience` to the intended API audience. Align website OIDC configuration with backend token expectations; oauth2-proxy `--set-authorization-header` forwards ID tokens. Gateways forwarding JWT access tokens should select their verified token header through `config.authorization.adminJwtHeader`; cookie-free native clients can still use `Authorization` when that configured header is absent. The frontend's nginx API proxy also supports local Service port-forwards and resolves the backend Service under the standard `cluster.local` DNS domain.

Public REST excludes `/v1/*` ingestion routes, and Ingress never routes `/v1` to a receiver. Collection is disabled by default.

Set `telemetry.enabled=true` to add the private collector listener to the existing API container and expose it through a ClusterIP Service targeting the core Pod. `telemetry.port` and `telemetry.servicePort` default to 4318 and independently select the listener and Service ports. Exporters authenticate with a user personal access token granting telemetry write access or a verified workspace access JWT. No collector Secret is required. The chart manages receiver enablement, host and port; do not override these through container environment values.

`umbod api serve` serves public REST and private collection in one process and event loop. Both enabled primary listeners must start for readiness; failure stops siblings. Collector writes and administrator reads share the host-owned analytics runtime configured through `config.telemetryAnalytics`. With multiple replicas, collection requires `config.telemetryAnalytics.enabled=true` and explicit consent to store raw payloads for all signals. Set both `UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_ENABLED` and `UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_ALL_SIGNALS` to `true` in `core.api.env` only if retaining potentially sensitive raw data is acceptable. Otherwise leave collection disabled. There is no standalone collector Deployment, image, resource allocation or PVC. The retired `telemetry.image`, `telemetry.analytics`, and `telemetry.persistence` settings are unsupported. Independently deployed `umbod telemetry serve` remains available outside this chart, but its analytics history is not automatically dashboard-visible.

## Security and operations

Pods disable service-account token mounting, use the RuntimeDefault seccomp profile, prevent privilege escalation, and drop Linux capabilities. The frontend runs as nginx UID/GID 101 with non-root enforcement and writable temporary paths. Backend images do not yet force a numeric user; read-only root filesystems are not enabled. Resource requests, limits, HTTP readiness probes, and HTTP liveness probes are enabled by default.

Run the chart tests after installation:

```sh
helm test umbod
```

The tests verify API, MCP, and independent frontend health through their ClusterIP Services, runtime public configuration caching, deep-link SPA routing, and missing asset/API 404 behavior. They also verify RFC 9728 protected-resource metadata, OAuth authorization-server metadata, and the MCP `WWW-Authenticate` discovery challenge.

Run the isolated two-Pod test from `umbod/` with `bash deploy/helm/umbod/scripts/kind-install-test.sh --replica-test`. It requires uv and OpenSSL. It starts temporary PostgreSQL and MinIO containers outside Kubernetes, checks MCP tool visibility with independent clients connected directly to each Pod, verifies cross-Pod uploads and analytics reads before and after the ingesting Pod is replaced, and uses a disposable TLS provider to verify Personal OAuth after the initiating Pod is deleted. The replacement Pod must reject callback replay without a second token exchange. Test storage is removed on exit, so this test does not support `UMBOD_KIND_KEEP_CLUSTER=true`.

Run the same Docker-based single-Pod Kind installation used by CI from `umbod/`:

```sh
deploy/helm/umbod/scripts/kind-install-test.sh
```

The script builds the core and frontend images, creates a Kubernetes 1.32 Kind cluster, loads the images, installs the chart without an installed selection using `ci/kind-values.yaml`, verifies analytics environment configuration and separate initialized SQLite schemas in the running API, and runs the Helm tests. It verifies that a live writer and a newer database each block upgrades, then retries from revision 1 and checks data preservation. It also verifies public ingestion is absent, enables the co-hosted private collector with custom container/Service ports, checks ingestion with a user telemetry token and shared analytics through the API, and checks core persistent storage across Pod replacement. Archive mode requires both `--core-image-archive` and `--frontend-image-archive`. It deletes the cluster afterward. Set `UMBOD_KIND_KEEP_CLUSTER=true` to retain the cluster for investigation.

## Validation

Run the validation script from any directory:

```sh
umbod/deploy/helm/umbod/scripts/validate.sh
```

The script runs strict Helm linting, renders the chart with the CI values, validates the Kubernetes resources with kubeconform and the chart-specific validators, checks analytics defaults, enablement, path overrides and negative schema cases, validates default and custom-port co-hosted collector rendering, API-only listener configuration, public ingress exclusion and invalid collector settings, and verifies that the chart can be packaged. Temporary rendered and packaged artifacts are removed automatically.

CI runs three independent Helm jobs. Chart validation lints, renders, checks architecture and [replica constraints](scripts/validate-replicas.sh), and packages the chart. Schema validation runs kubeconform against Kubernetes 1.25, the chart's minimum supported version, and Kubernetes 1.32, 1.33, and 1.34. Installation validation invokes `scripts/kind-install-test.sh`, which builds core and frontend images in the Kind job without uploading artifacts. The same script performs local and CI cluster creation, image loading, chart installation, workload waiting, Helm tests, diagnostics, and cleanup.
