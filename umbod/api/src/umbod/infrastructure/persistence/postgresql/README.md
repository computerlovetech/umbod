---
type: Software Module
title: PostgreSQL persistence adapter
description: Async Psycopg adapter and application-scoped PostgreSQL persistence runtime.
---

# Files

- [baseline_ddl.py](./baseline_ddl.py) — Frozen revision 1 table definitions with schema-qualified creation.
- [baseline.py](./baseline.py) — Revision 1 key policies, indexes, constraints and validation.
- [migration_commands.py](./migration_commands.py) — Read-only PostgreSQL status and explicit migration execution.
- [migrations.py](./migrations.py) — Schema-qualified migration history under the PostgreSQL transaction advisory lock.
- [config.py](./config.py) — PostgreSQL connection settings, DSN and schema validation, and error redaction.
- [runtime.py](./runtime.py) — Checks connectivity, prepares the application schema, and closes the application-scoped pool.
- [factories.py](./factories.py) — Creates async PostgreSQL connection pools with sanitized connection errors.
- [sdk_connectors.py](./sdk_connectors.py) — Revision 10 SDK table renames, description constraints and transactional data upgrade.
- [skill_grants.py](./skill_grants.py) — Revision 15 removes target kind checks in place and verifies migrated skills before retiring the legacy table.
- [grant_targets.py](./grant_targets.py) — Copy revision 14 typed grants, backfill revision 16 scopes and verify grant keys and lookup indexes.
- [schema_preparation.py](./schema_preparation.py) — Applies and validates revisions including the administrator review upgrade and revision 11 webhook table and expiry index.
- [database.py](./database.py) — Opens read snapshots and coordinates writes and schema preparation across pools.
- [session.py](./session.py) — Executes typed reads and mutations with query spans that omit SQL and parameters.
- [compiler.py](./compiler.py) — Compiles validated query and table descriptors to parameterized PostgreSQL statements.
- [value_mapping.py](./value_mapping.py) — Maps canonical persistence values at the Psycopg boundary.
- [key_history.py](./key_history.py) — Stores generated-key history transactionally and rejects implicit policy upgrades.
