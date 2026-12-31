---
type: Software Module
title: SQLite persistence
description: SQLite query adaptation, provider-injected database operations and backend-local resource assembly.
---

# Files

- [baseline.py](./baseline.py) — Frozen SQLite revision 1 table and index definitions, including legacy rebuild targets.
- [migration_commands.py](./migration_commands.py) — Read-only SQLite status and explicit migration execution.
- [migrations.py](./migrations.py) — SQLite migration history inside the schema write transaction.
- [database.py](./database.py) — SQL sessions, statement-free query spans, serialized usage writes and transactions using an injected connection provider.
- [cancellation.py](./cancellation.py) — SQL interruption, queued-statement cancellation guards, and shielded rollback before lease release.
- [factories.py](./factories.py) — Matching SQLite database and provider assembly with explicit pooled and unpooled choices.
- [compiler.py](./compiler.py) — Typed persistence query compilation to SQLite statements.
- [identifiers.py](./identifiers.py) — SQLite identifier validation and quoting.
- [value_mapping.py](./value_mapping.py) — Typed column encoding and SQLite value decoding.
- [sdk_connectors.py](./sdk_connectors.py) — Revision 10 SDK table renames, description constraints and transactional data upgrade.
- [skill_grants.py](./skill_grants.py) — Revision 15 rebuilds typed grant tables without kind limits and verifies migrated group skills before retiring legacy storage.
- [grant_targets.py](./grant_targets.py) — Copy revision 14 typed grants, backfill revision 16 scopes and verify grant keys and lookup indexes.
- [schema_preparation.py](./schema_preparation.py) — Applies and validates revisions including the administrator review upgrade and revision 11 webhook table and expiry index.
- [current_schema.py](./current_schema.py) — Checks required application columns, key policies and SQLite indexes.
- [legacy_schema.py](./legacy_schema.py) — SQLite-specific upgrades and backfills for existing application data.
- [schema_validation.py](./schema_validation.py) — Validation of non-reusing generated integer key schemas.
- [__init__.py](./__init__.py) — SQLite adapter exports.

# Related links

- [Connection infrastructure](../../connections/README.md) — Managed leases, pool lifecycle and shared SQLite connection configuration.
- [Persistence runtime](../runtime.py) — Application-owned provider startup, schema readiness and draining shutdown.
