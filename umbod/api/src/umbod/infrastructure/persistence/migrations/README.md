---
type: Software Module
title: Application database migrations
description: Forward-only application schema revisions shared by SQLite and PostgreSQL readiness.
---

# Migration contracts

- [operations.py](./operations.py) — Operator contract for inspecting and applying application revisions.
- [history.py](./history.py) — Validated revision identities and the transaction-bound history port.
- [runner.py](./runner.py) — Checks the recorded prefix and applies pending revisions in order.
- [sdk_connectors.py](./sdk_connectors.py) — Revision 10 ownership checks and migration of scoped connector state, configuration and grant identities.
- [sdk_records.py](./sdk_records.py) — Structured SDK settings and review upgrades, including expiry of incompatible pending requests.

# Driver integration

- [SQLite](../sqlite/schema_preparation.py) — Serializes baseline adoption, the revision 2 filesystem lookup index and current schema checks.
- [PostgreSQL](../postgresql/schema_preparation.py) — Coordinates revision application and filesystem index validation across pools.
