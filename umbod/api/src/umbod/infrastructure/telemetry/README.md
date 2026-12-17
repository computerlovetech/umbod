---
type: Software Module
title: Telemetry infrastructure
description: Independent analytics runtime composition and backend implementations.
---

# Files

- [Exports](__init__.py) — Configured analytics runtime composition entrypoint.
- [Composition](composition.py) — Configured selection and disabled analytics behavior.
- [Backfill composition](backfill_composition.py) — Opens the configured analytics archive without running server maintenance.
- [Replay composition](replay_composition.py) — Internal preview and apply factory; initialize the configured analytics runtime separately before replay.
- [Projection](projection.py) — Decodes archived exports into GenAI activities or per-position dispositions.
- [Projection worker](projection_worker.py) — Runs mapping off the event loop and supervises polling and outage retries.
- [Projection logging](projection_logging.py) — Sanitized worker failure events without payloads or credentials.
- [Collection queries](collection_queries.py) — Retention-aware receipt aggregates scoped to the authenticated owner.
- [Normalized activity](normalized_activity.py) — Map existing normalized logs without requiring raw capture.
- [Usage report](usage_report.py) — Streams owner evidence in bounded batches for alias resolution and usage without truncating totals.
- [Log counts](log_counts.py) — Parameterized count queries, filters, time buckets and response mapping for both databases.
- [Write rows](write_rows.py) — Validated log dimensions and digest-bearing raw receipt parameters.
- [Projection rows](projection_rows.py) — Receipt integrity, owner validation and evidence serialization.
- [Retention worker](retention_worker.py) — Archive sweep scheduling, retries and recovery signals.
- [Retention events](retention_events.py) — Safe snapshots of archive sweep failure and recovery.
- [Retention logging](retention_logging.py) — Backend-labelled archive sweep diagnostics.
- [Values](values.py) — Exact UTC microsecond conversions.
- [PostgreSQL](postgresql/README.md) — Shared cluster analytics storage, worker claims, retention and replay.
- [SQLite](sqlite/README.md) — Independent analytics storage and SQL aggregation.
