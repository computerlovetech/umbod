---
type: Software Module
title: "Persistence kernel"
description: "Backend-neutral persistence contracts and deferred read planning for bounded-context stores."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [data_migrations.py](./data_migrations.py) — Run each data migration once per schema and commit its completion marker with its writes.
- [plan.py](./plan.py) — Deferred read plans and results over read-only sessions or write transactions.
- [ports.py](./ports.py) — Read snapshots, primary write transactions, and fail-fast serialized writes with explicit contention errors.
- [query.py](./query.py) — Typed queries, strict range predicates for indexed retention, and explicit non-reusing integer-key schemas.
- [runtime.py](./runtime.py) — Runtime readiness and lifecycle.

# Related decisions

- [ADR-009: Explicit deferred read planning](../../../../../project/architecture-records/ADR-009-deferred-read-planning.md) — Request-scoped persistence read plans.
