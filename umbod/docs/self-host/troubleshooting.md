---
description: Fix a failing Umbod installation and trace a failed request or tool call through the logs.
---

# Troubleshooting

Commands assume the `umbod` namespace and release name.

## Get the facts

```bash
kubectl -n umbod get pods
kubectl -n umbod describe pod -l app.kubernetes.io/component=core
kubectl -n umbod logs deploy/umbod-core -c api
kubectl -n umbod logs deploy/umbod-core -c mcp
kubectl -n umbod exec deploy/umbod-core -c api -- umbod config validate
```

## Installation

| Symptom | Cause and fix |
| --- | --- |
| Core Pod does not start | A required setting is missing. Read the `api` and `mcp` logs: the first error names the variable. Most often `UMBOD_ROOT_SECRET` or an OIDC value |
| Core Pod is stuck in `Init` | Inspect the Pod events and `migrate-database` logs for storage or migration failures |
| Installed connector is absent or out of date | Check API and MCP startup diagnostics, [selection and generation](operate.md#deliver-installed-sdk-connectors), then look for a pending revision. Failed delivery does not replace the active revision |
| Data is gone after a restart | `persistence.enabled` is `false` |
| Browser sign-in loops, or the workspace shows errors after sign-in | The [gateway](install.md#3-put-a-sign-in-gateway-in-front) redirects `/api` instead of answering `401`, or does not forward the access token |
| Signed in, but **Administration** is missing | The user is not in `config.authorization.adminGroup`, or `adminMembershipClaim` does not name the claim your provider puts groups in |
| Redirects go to the wrong address | `config.publicOrigins` does not match the address users open |
| Agent sign-in fails | The gateway protects `/mcp` or the [open routes](install.md#3-put-a-sign-in-gateway-in-front), or `publicOrigins.mcp` is wrong |
| Agent signs in but sees no tools | Access is missing. See [why a user cannot see a tool](../use/connectors.md#when-a-user-cannot-see-or-use-a-tool) |

## Trace a failed request

1. Find the `X-Request-ID` header of the failing response. `X-Umbod-Version` and `X-Umbod-Revision` identify the build.
2. Search the logs for that request ID. MCP invocation completions (`event.name=mcp.invocation.completed`) and application failures (`event.name=application.failure`) include it as `request.id` when logged within an HTTP request. Background records may not have a request ID. `request.id` identifies one HTTP request. Use the top-level `trace_id` to follow the operation across services and `span_id` to distinguish individual steps.
3. Read these fields on the matching record:

    | Field | Tells you |
    | --- | --- |
    | `mcp.failure.category`, `.origin`, `.stage`, `.reason` | What failed and where |
    | `mcp.downstream.response_received` | Whether the connected service answered |
    | `mcp.downstream.http.status_code` | The connected service's status, not Umbod's |
    | `oauth.stage`, `oauth.reason` | Where a Personal connector sign-in failed |

Rejected requests (validation, permissions) log at `WARNING`. Unexpected failures log at `ERROR`.

Do not repeat a write because its response failed. The write may have gone through.

### Diagnose MCP Events discovery and subscriptions

In the public MCP server's `INFO` logs or Loki, filter for `event.name=mcp.protocol.completed`. First confirm that a known authenticated scan produces the expected `mcp.method` records. Then note the times of a ChatGPT rescan and subscription attempt separately. Compare each window with that control on the same `mcp.route` (`public` for direct requests, `proxy` for connector-scoped requests). Check `mcp.protocol.version` and `mcp.outcome` on each record.

| `mcp.method` | What to check on success |
| --- | --- |
| `initialize`, `server/discover` | `mcp.events.advertised` indicates the top-level Events capability, `mcp.events.extension` the native Events extension, and `mcp.tools.advertised` the tools capability. Advertisement does not mean the client listed events. |
| `tools/list` | `mcp.tools.count` counts tools on the returned page. This confirms a tool scan only. |
| `events/list` | `mcp.events.count` counts events on the returned page; `mcp.events.webhook_count` counts those supporting webhooks. |
| `events/subscribe`, `events/unsubscribe` | The server handled a subscription or renewal, or a cancellation, respectively. Success does not prove client receipt or webhook delivery. |

For `mcp.outcome=rpc_error`, check `mcp.rpc.error_code`: `-32015` indicates callback verification failure, `-32027` native callback verification failure, `-32023` an event or subscription not found, and `-32024` access denied. Codes outside the allowlist appear as `other`.

Missing records cannot prove that no request was sent. Requests rejected before SDK dispatch produce no completion record. Check gateway logs and log collection before drawing conclusions.

#### Check which Events adapter ran

Use `https://<host>/mcp` for every client. For each direct, authenticated MCP `2026-07-28` request, the public server applies its built-in policy. Compare the sanitized fields `mcp.client.family`, `mcp.events.adapter` and `mcp.events.selection_source` across discovery, listing and subscription records, including errors.

| Client family | Adapter | Selection source | Discovery and catalogue | Callback verification failure |
| --- | --- | --- | --- | --- |
| `chatgpt`, `openai_mcp` | `original` | `family` | Events extension, historical titles and order in one page; a non-null cursor returns `-32602` | `-32015` |
| `claude`, `unknown` | `native` | `default` | Events extension, sorted and paginated catalogue | `-32027` |

Both support polling and signed webhooks. Only `original` sets `mcp.events.original_discovery=true`. Legacy sessions using `initialize` retain the `openai` adapter (source `legacy`), top-level `events: {}` alias and webhook-only catalogue. Callback verification failures for these sessions return `-32015`.

Treat `mcp.client.family` as an untrusted hint, never as an identity or permission. Umbod compares the exact client name and whitespace-separated User-Agent product names (before `/`), ignoring case. When hints disagree, `chatgpt` wins over `openai-mcp` (logged as `openai_mcp`), then `claude` (including `claude-code` and `claude-desktop`), then `unknown`. Neither the family nor a successful scan proves ChatGPT activated subscriptions.

### Investigate an interrupted MCP POST

Search for `event.name=mcp.transport.client_disconnected` at warning level. This event does not require HTTP access logging. Use `request.id` to find related records. When available, group by `mcp.client.id_hash` (authenticated client ID, keyed per MCP app instance and reset on restart) and match `mcp.session.id_hash` to session logs. A new session may not yet have a session header.

When `http.client.disconnect_observed=true`, compare `http.request.body.received_bytes` with `http.request.content_length` (if declared). The count reflects bytes delivered to the MCP route, not necessarily all bytes received by the proxy. `http.server.duration_ms` measures time from route entry until the disconnect was observed. Repeated durations can point to a deadline. Compare with proxy and client logs before attributing the disconnect to either side.

### Follow a trace in Grafana

Umbod generates a request ID independently of the caller. A single valid W3C `traceparent` continues a distributed trace; missing, malformed or repeated values start a new one. The caller can choose a trace ID, so never use it as proof of identity. Umbod does not forward inbound baggage or vendor state. Shared outbound HTTP and MCP clients propagate `traceparent` for eligible requests, excluding recognized signed requests.

In Loki, select the service streams and filter for the trace ID. For container logs wrapped in a JSON `log` field, use `| json log="log" | line_format "{{.log}}" | json trace_id="trace_id" | trace_id="<32 lowercase hex digits>" | __error__=""`. For plain JSON logs start at the second `json` stage. Keep IDs out of indexed stream labels.

Log correlation works without a trace backend. For a span timeline, configure `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` on API and MCP with the full OTLP HTTP/protobuf URL ending in `/v1/traces`. Use a trusted collector over TLS and provide any required `OTEL_EXPORTER_OTLP_TRACES_HEADERS` through secret management. Recreate both services. Send the collector's traces to Tempo and add that backend as a Grafana datasource. In Explore, select Tempo and search for the trace ID from a new sampled request. An unsampled parent still produces correlated logs but no exported spans. Umbod's own telemetry ingestion endpoint is not a trace database.

### Diagnose an S3 failure

Filter for `event.name=s3.operation.failed`. Check `operation`, `category`, `aws.error_code`, `status_code`, `elapsed_ms` and `retryable`. Unknown codes are reported as `unknown`; status `0` means no recognized response status. A missing object during upload verification is an expected conflict and stays quiet. Missing stored content is reported. A retryable failure suggests a transient condition, not confirmation that a write failed. The event excludes bucket names, keys, URLs, credentials, response bodies and raw exception messages.

## Diagnose a scheduled connector discovery failure

Find `Downstream MCP discovery failed` in the MCP logs. Group warnings by `connector.id_hash`; `failure_count` counts consecutive recorded failures and resets after recovery.

| Field | Tells you |
| --- | --- |
| `discovery.reason`, `discovery.stage` | What failed and where, when known |
| `discovery.elapsed_ms` | Time spent in discovery before the failure, excluding retry backoff |
| `discovery.timeout_ms` | Configured capability-probe budget for the current hop, not proof it expired |
| `discovery.downstream.http.status_code` | The downstream status, if an HTTP response was available |
| `exception.type`, `exception.stacktrace` | Sanitized exception type and stack frames, if an exception was caught |

Set `UMBOD_LOG_DETAIL_PROFILE=concise` in the server process environment to omit stack frames from downstream MCP discovery warnings on stdout. All other fields and log events are unchanged. The default, `standard`, keeps the frames. Unsupported values prevent startup. This setting is independent of `UMBOD_LOG_LEVEL`. For Docker Compose, recreate the affected containers after changing it. For Helm, set it in `core.mcp.env` for the MCP container.

For failures affecting the whole periodic job, filter on `operation=periodic_discovery`. `persistence_busy` means storage was temporarily unavailable during connector listing or the sweep; discovery will try again on the next scheduled sweep. `unexpected_task_exit` appears at `ERROR` as `Periodic downstream MCP discovery stopped`; check the MCP instance before relying on its discovery results.

## Diagnose telemetry ingestion and retention

For an OTLP `503`, look for `OTLP export unavailable` in the receiver’s logs. `telemetry.signal` identifies logs, metrics, or traces. `telemetry.stage` distinguishes `authentication`, `stdout_delivery`, and `analytics_append`; `telemetry.reason` identifies the unavailable dependency. Repeated reports for the same signal and reason are limited to one per minute per receiver instance. If stdout is broken, look for the diagnostic on stderr.

`Analytics archive retention sweep failed` means the raw archive cleanup will retry without taking analytics offline. Only the first failure in a streak is logged. `Analytics archive retention sweep recovered` reports the number of failed attempts before cleanup succeeded.

## Diagnose a downstream capability collision

`Downstream MCP capability collision` warns that a shared MCP catalog has multiple entries for the same public prompt name or resource identifier. Competing entries are withheld where they collide. `collision.kind` identifies the category, and `collision.entry_count` counts the competing entries. The warning uses an opaque `collision.identifier_hash` rather than logging the identifier. The hash is local to the running MCP instance, so it differs across replicas and restarts. Repeated listings do not repeat the warning.

## Diagnose MCP runtime synchronization

If MCP returns `503` with `Runtime synchronization unavailable`, look for `MCP runtime projection synchronization failed` in that instance’s logs. There is one error per failed attempt. `projection.phase` distinguishes startup (`bootstrap`) from polling (`poll`). `projection.stage` identifies the failed step: `checkpoint_read`, `event_read`, `reconcile`, or `checkpoint_write`.

`projection.last_applied_sequence` is the last checkpoint acknowledged by that instance. A failed checkpoint write does not prove that the store did not commit it. The background poller retries after a failure; a bootstrap failure prevents startup.

## What Umbod keeps out of logs

By default, application logs omit sensitive content such as credentials, request or response bodies, tool arguments or results, OAuth callback queries, personal data, and signed URLs. In `standard` and `concise`, `UMBOD_LOG_LEVEL=debug` makes known Uvicorn startup and shutdown messages readable without exposing their arguments or other framework messages. Apply the same privacy rules to your gateway and log pipeline.

The local Docker Compose stack defaults to `raw` at `info`. All profiles show recognized FastMCP OAuth failures as fixed messages without provider text or credential values. Even in `raw`, Umbod suppresses unsafe authentication and transport messages and recognizable credentials. MCP audit, tool invocation, and capability logs correlate sessions using `mcp.session.id_hash`, not the original session ID.

Use `UMBOD_LOG_LEVEL=debug` if you also need debug records. Raw logs can still contain unrecognized secrets or personal data from other sources. Keep `raw` local; use `UMBOD_LOG_DETAIL_PROFILE=standard` for production and forwarded logs. Recreate API and MCP after changing Compose settings.

HTTP access logs are disabled by default. Start `umbod local serve --log-level info --access-log` in Local mode, or set `UMBOD_ACCESS_LOG_ENABLED=true` for a configured API, MCP, or telemetry server and restart it. For Docker Compose, recreate the API and MCP containers after changing the setting. Use `--no-access-log` or set the variable to `false` to turn them off without changing application logging.

Suppress query strings and full request URLs in reverse proxy, ingress, CDN and tracing logs, including error logs. The `token` query parameter on `/api/filesystem/downloads/{node_id}/transfer` is a bearer credential. Forward it to Umbod but never record it. Anyone with the URL can download the file repeatedly for up to five minutes, subject to current file policy and revision. For user logins, group claims come from issuance; signing out does not revoke the URL. Agent downloads depend on current membership and the original token remaining valid.

Filter on `logger.name=umbod.http.access` at `INFO`. These records contain the HTTP method, registered route template (or `unmatched`), response status, and milliseconds to response headers. `http.request.body.size` counts body bytes (excluding headers) and is included only if the server observed the complete body by the time the request was logged. It does not rely on `Content-Length`. The logs never include body contents, actual paths, IDs in path parameters, client addresses, or query strings. Dedicated Prometheus scrape ports are excluded. Proxies and frontend servers manage their own logs separately.

A recorded status means the app supplied response headers and the ASGI `send()` call returned. It does not prove the client received them. A null status means no such response start was observed; the timing then measures until the app returned or raised. `http.client.disconnect_observed=true` means the app received a disconnect notification before the record was written. It does not show whether any work completed, and `false` does not prove the client stayed connected. These records do not replace exception logs.

[Telemetry](telemetry.md) is different: it stores what agents send, unredacted.
