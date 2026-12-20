---
description: Turn on the private OTLP collector and analytics storage so agents can send logs to Umbod.
---

# Collect telemetry

Let agents send their logs to Umbod so you can see what they do in [Dashboard](../use/dashboard.md). Collection is off by default.

!!! warning "Logs can contain prompts and personal data"
    Umbod stores what agents send and does not redact it. Decide who may see it and how long you keep it before you turn this on.

## Turn it on

1. Add to your values file:

    ```yaml
    telemetry:
      enabled: true
      publicBaseUrl: https://telemetry.example.com   # the address agents reach the collector at

    config:
      telemetryAnalytics:
        enabled: true
    ```

2. Run the `helm upgrade --install` command from [Install](install.md#4-install) again.
3. Make the collector reachable for your agents at `publicBaseUrl`, over HTTPS. It is the `umbod-telemetry` Service on port `4318`. Keep it off the public Umbod ingress.

`telemetry.enabled` turns on the collector. `config.telemetryAnalytics.enabled` stores logs for **Dashboard → Activity**. `publicBaseUrl` only tells the installer where to point agents.

## Analytics storage

In **cluster mode**, enabling analytics creates `analytics_*` tables in the configured PostgreSQL database and schema. Every API replica uses the same tables for receipts, background processing, reports and retention. There is no local fallback on failure. Use a trusted schema, grant the application role permission to create tables and indexes there, protect database connections and backups, and budget up to eight extra database connections per API replica.

Use identical PostgreSQL credentials, schema and retention settings on all replicas. `umbod telemetry serve` uses the same server configuration as the API, including authentication, root secret and application database. Point it at the same token registry so issuance and revocation apply to both processes. For Helm's isolated multi-replica test profile, enabling collection requires analytics and both raw archive settings below. Do not opt in unless storing all three signals is approved.

In **standalone mode**, analytics still uses its own SQLite file, even when application storage uses PostgreSQL. Do not share that file across nodes. Switching deployment modes does not import, delete or merge existing SQLite history. Back it up before switching; PostgreSQL reports only show data in the selected database and schema.

## Connect agents

The simplest way: users install their agent [with telemetry](../use/connect-agents.md#send-agent-logs-to-umbod). Their logs are then attributed to them.

To configure an exporter by hand:

| Setting | Value |
| --- | --- |
| Protocol | OTLP over HTTP, JSON or protobuf. gRPC is not supported |
| Endpoints | `/v1/logs`, `/v1/metrics`, `/v1/traces` |
| Authorization | `Bearer <token>`: a user's [personal access token](../reference/rest-api.md#personal-access-tokens) or a signed workspace access token with `telemetry:write` |
| Maximum request size | 10 MiB |

Use a separate personal token for each user's exporter. For OAuth, the workspace issuer must grant `telemetry:write` in the access token's space-separated `scope` or `scp` claim, with the same issuer and API audience used by REST. Use an API audience distinct from the OIDC client ID. If the audience includes the client ID, the issuer must explicitly identify access tokens with `token_use: access` or the signed `at+jwt` header type. ID tokens, cookies and MCP agent credentials are not ingestion credentials.

When upgrading, remove `telemetry.bearerTokenSecret` and the old shared secret. Switch exporters to user credentials before upgrading. Existing unowned records stay unowned. Only local development can explicitly allow requests without credentials; supplied credentials are always verified.

Umbod attributes exports to the verified issuer and subject, not to names in the payload. A log dimension containing a NUL character is treated as missing; the original payload is unchanged when archived. By default the collector sends exports to standard output. Enabling the all-signal archive replaces that output with durable storage.

**Check:** run a tool in a connected agent and confirm the collector returns `200` for its log export. Look for the execution in **Dashboard → Activity → Tools**. A successful export alone does not mean Umbod recognized an operation.

| Response | Cause |
| --- | --- |
| `401` | Wrong or missing token |
| `403` | Workspace token lacks `telemetry:write` |
| `413` | Batch too large |
| `415` | Wrong content type or encoding |
| `503` | Ingestion is disabled, or verification or storage is unavailable |

## Raw telemetry archive

To keep the original log batches so you can reprocess them, set `UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_ENABLED=true` in `core.api.env`. Batches are kept for 30 days (`UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_RETENTION_DAYS`).

To also retain metrics and traces, explicitly set `UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_ALL_SIGNALS=true` alongside the raw archive and analytics settings. The application defaults both archive switches to false. Docker Compose defaults log archival to the analytics setting (enabled unless overridden), but still requires an explicit opt-in for traces and metrics. With all signals enabled, the collector acknowledges nonempty exports only after the database commits. If storage is unavailable, the collector returns `503`; it does not fall back to stdout. Empty exports create no receipt.

Raw batches contain the full decompressed OTLP body, which can include prompts, tool arguments, results and identifiers. Before enabling capture, approve the data and retention policy, restrict file access, encrypt the analytics volume and backups, and provision capacity for the expanded archive. The collector does not encrypt SQLite files itself. Turning capture off stops new archival; it does not erase existing batches.

Back up the analytics database before upgrading. The standalone receiver upgrades the SQLite archive to schema 7, preserving earlier log links. Earlier batches have no recorded integrity digest. New batches have a SHA-256 digest and use the same receipt-time retention policy for all signals.

Reprocess logs with `umbod telemetry backfill --from <time> --to <time>`. It previews by default. Add `--apply` to rewrite the stored logs. This command excludes metrics and traces and does not rewrite background projections.

## Background processing

All-signal archival starts a worker that processes retained, unexpired batches, including earlier archived logs. It stores mapped activities and their evidence for Activity reports. Matching execution or trace identities can combine evidence from logs and spans. Conflicting measurements are marked unavailable rather than added together. Supported GenAI token counters and histograms are stored as measurements, never as individual operations. Other metrics remain unmapped. Raw retention does not delete derived activities or measurements. Schema upgrades preserve completed projections; they do not reprocess historical receipts. Turning off all-signal archival pauses processing; raw retention continues while analytics is enabled.

A worker claims one batch for 60 seconds. If the process stops, another worker using the same database can reclaim it when the lease expires. The old worker cannot publish after losing the lease. After five unsuccessful attempts the batch is isolated; an integrity failure isolates it immediately. Once the cause is resolved, run `umbod telemetry retry --batch-id <id>` with the server configuration to requeue a failed batch before retention expires. This cannot requeue completed batches.

PostgreSQL workers use the database clock and skip locked receipts. No leader election or sticky sessions are needed. A worker can process a receipt accepted by another replica.

## Check collection

`GET /api/me/activity/collection` reports retained batches for the signed-in account. Administrators can use `GET /api/admin/activity/collection` to include all users’ batches. Supply RFC 3339 timestamps for `from` (inclusive) and `to` (exclusive), up to 90 days apart. Optionally select a single `signal`: `logs`, `metrics` or `traces`.

Counts are grouped by signal and processing state, not by operation. The report includes the last receipt time and the age of the oldest pending batch in that window. Unowned traffic and expired batches are excluded. An empty result does not prove that no exports arrived. The report does not yet identify gaps or attribute receipts to harnesses.

## Mark your own activity

Agents that are not Claude Code or Codex can label their logs so the reports recognize them:

| Attribute | Values |
| --- | --- |
| `umbod.activity.kind` | `tool_call`, `file_read`, `file_edit`, `skill_activation` |
| `umbod.activity.outcome` | `success`, `failure`, `unknown` |
