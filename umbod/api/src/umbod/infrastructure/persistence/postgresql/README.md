---
type: Software Module
title: PostgreSQL persistence adapter
description: Async Psycopg adapter for the application database port, not yet enabled in runtime composition.
---

# Files

- [factories.py](./factories.py) — Owns the async connection pool for an existing PostgreSQL schema.
- [database.py](./database.py) — Opens read snapshots and coordinates writes and schema preparation across pools.
- [session.py](./session.py) — Executes typed reads and mutations within existing database transactions.
- [compiler.py](./compiler.py) — Compiles validated query and table descriptors to parameterized PostgreSQL statements.
- [value_mapping.py](./value_mapping.py) — Maps canonical persistence values at the Psycopg boundary.
- [key_history.py](./key_history.py) — Stores generated-key history transactionally and rejects implicit policy upgrades.
