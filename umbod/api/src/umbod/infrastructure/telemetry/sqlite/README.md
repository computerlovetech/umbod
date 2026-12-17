---
type: Software Module
title: SQLite telemetry analytics
description: File-backed analytics storage independent of application persistence.
---

# Files

- [config.py](./config.py) — Analytics settings, local path validation, and application database file separation.
- [Database](database.py) — Path isolation, readiness, SQLite sweeps, and shutdown coordination.
- [Schema](schema.py) — Database identity, transactional schema upgrades, and unavailable historical normalization evidence.
- [Projection schema](projection_schema.py) — Indexed receipt queue, lease metadata, derived facts and evidence links.
- [Projection store](projection_store.py) — Atomic claims, lease fencing, completion, retry and failed batch isolation.
- [Reader](reader.py) — Parameterized SQL counts, grouping, filtering, and time buckets.
- [Collection reader](collection_reader.py) — Retained receipt counts by owner, signal and processing state.
- [Writer](writer.py) — Atomic OTLP receipts with integrity digests and linked normalized log records.
- [Backfill](backfill.py) — Existing-schema connections and log-only receipt selection.
- [Replay](replay.py) — Reads eligible archives and replaces only the selected batch’s unified rows atomically.
- [Retention](retention.py) — Raw archive cutoff and expiry.
