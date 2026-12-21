---
type: Software Module
title: "Persistence infrastructure"
description: "Database driver composition and schema readiness."
---

# Files

- [migration_composition.py](./migration_composition.py) — Selects migration commands for the configured durable store.
- [migrations](./migrations/README.md) — Ordered, forward-only application revisions and migration history validation.
- [settings.py](./settings.py) — In-memory and SQLite connector-store settings and durability detection.
- [runtime.py](./runtime.py) — Application-scoped backend selection, pool startup, schema readiness, and shutdown.
- [schema_preparation.py](./schema_preparation.py) — Application table registration, including data migration markers and personal usage rollups, and group reconciliation.
- [group_reconciliation.py](./group_reconciliation.py) — Persisted group catalogue reconciliation.
- [inmemory/](./inmemory/) — In-memory database adapter.
- [sqlite/](./sqlite/README.md) — Provider-injected SQLite adapter, backend-local resource factories and transactional metadata upgrades.
- [postgresql/](./postgresql/README.md) — Async PostgreSQL database adapter and cross-pool transaction coordination.
