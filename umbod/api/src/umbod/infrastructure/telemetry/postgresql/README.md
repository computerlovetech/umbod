---
type: Software Module
title: PostgreSQL telemetry analytics
description: Shared analytics tables, transactional projection workers and operator maintenance for cluster deployments.
---

# Files

- [Database](database.py) — Schema-scoped transactions, connection pool ownership, retention and background worker lifecycle.
- [Schema](schema.py) — Advisory-locked initialization and analytics schema version checks independent of application migrations.
- [Writer](writer.py) — Atomic raw receipts and linked normalized log inserts.
- [Reader](reader.py) — Scoped Activity projections bounded by the snapshot watermark.
- [Collection reader](collection_reader.py) — Retained receipt counts by owner, signal and processing state.
- [Projection store](projection_store.py) — Skip-locked claims, database-clock leases, fenced publication, retries and recovery.
- [Backfill](backfill.py) — Bounded selection of retained log receipts for operator replay.
- [Replay](replay.py) — Digest verification, receipt locking and transactional log replacement.
