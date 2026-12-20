---
type: Software Module
title: Backend test support
description: Test-only adapters and acceptance drivers for backend behavior tests.
---

# Files

- [__init__.py](./__init__.py) — Public test-only MCP metric support exports.

- [activation.py](./activation.py) — In-memory capability activation store.
- [admin_overview.py](./admin_overview.py) — In-memory administration snapshot reader.
- [administrator_configuration.py](./administrator_configuration.py) — In-memory administrator connector configuration catalogue.
- [approval_nonces.py](./approval_nonces.py) — In-memory approval nonce consumption.
- [collector_activity.py](./collector_activity.py) — Current UTC windows and uniquely identified OTLP tool exports for Activity tests.
- [configuration.py](./configuration.py) — Isolated application settings, in-memory current configurations and unavailable-secret adapter.
- [connector_plugins.py](./connector_plugins.py) — Connector plugin test support.
- [downstream_mcp_aggregates.py](./downstream_mcp_aggregates.py) — Database-backed connector aggregate arrangements.
- [filesystem](./filesystem/) — Filesystem acceptance drivers, policy decoding failures, and test adapters.
- [generators.py](./generators.py) — Test generators that fail before producing their first value.
- [groups.py](./groups.py) — In-memory group catalogue with transactional rollback.
- [icons.py](./icons.py) — Scripted favicon HTTP and discovery adapters.
- [mcp_metrics.py](./mcp_metrics.py) — Test-only in-memory invocation metric aggregation.
- [messaging.py](./messaging.py) — In-memory event stream, factory, and database event append failure injection.
- [native_tool_states.py](./native_tool_states.py) — Native tool state test support.
- [normalized_log_v1.json](./normalized_log_v1.json) — Frozen canonical version-1 evidence for backward-read, replay and persistence checks.
- [persistence_contracts.py](./persistence_contracts.py) — Backend-neutral records, schemas and operations shared by kernel and adapter contracts.
- [persistence_processes.py](./persistence_processes.py) — Spawn-safe SQLite claim and insert workers for process coordination checks.
- [persistence_reads.py](./persistence_reads.py) — Typed read-session recording for deferred-read execution budgets.
- [personal_discovery_events.py](./personal_discovery_events.py) — Discovery notifications, selective append failures and deterministic rollback snapshots.
- [personal_oauth_cases.py](./personal_oauth_cases.py) — OAuth attempt arrangements and controlled clock.
- [personal_runtime_cases.py](./personal_runtime_cases.py) — Authorized personal runtime arrangements.
- [personal_oauth.py](./personal_oauth.py) — Real memory persistence and explicit OAuth policy with production REST assembly.
- [rest_metrics.py](./rest_metrics.py) — In-memory REST request metrics.
- [signals.py](./signals.py) — Captured signal receiver failures.
- [sqlite_boundaries.py](./sqlite_boundaries.py) — AST-based test classification and SQLite boundary diagnostics.
- [telemetry_authentication.py](./telemetry_authentication.py) — Collector token verification and test owner identity.
- [telemetry_runtime.py](./telemetry_runtime.py) — In-memory telemetry ingestion, stored records, Activity projections and runtime lifecycle.
- [capability_operations.py](./capability_operations.py) — Activation and invocation policy operations for capability requests.
- [user_profiles.py](./user_profiles.py) — Fixed user profile provider.
