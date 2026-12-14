---
type: Software Module
title: PostgreSQL persistence adapter
description: Async Psycopg adapter and application-scoped PostgreSQL persistence runtime.
---

# Files

- [config.py](./config.py) — PostgreSQL connection settings, DSN and schema validation, and error redaction.
- [runtime.py](./runtime.py) — Checks connectivity, prepares the application schema, and closes the application-scoped pool.
- [factories.py](./factories.py) — Creates async PostgreSQL connection pools with sanitized connection errors.
- [schema_preparation.py](./schema_preparation.py) — Adds application indexes and checks before the runtime becomes ready.
- [database.py](./database.py) — Opens read snapshots and coordinates writes and schema preparation across pools.
- [session.py](./session.py) — Executes typed reads and mutations with query spans that omit SQL and parameters.
- [compiler.py](./compiler.py) — Compiles validated query and table descriptors to parameterized PostgreSQL statements.
- [value_mapping.py](./value_mapping.py) — Maps canonical persistence values at the Psycopg boundary.
- [key_history.py](./key_history.py) — Stores generated-key history transactionally and rejects implicit policy upgrades.
