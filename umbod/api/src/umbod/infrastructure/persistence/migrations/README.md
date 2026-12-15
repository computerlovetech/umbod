---
type: Software Module
title: Application database migrations
description: Forward-only application schema revisions shared by SQLite and PostgreSQL readiness.
---

# Migration contracts

- [operations.py](./operations.py) — Operator contract for inspecting and applying application revisions.
- [history.py](./history.py) — Validated revision identities and the transaction-bound history port.
- [runner.py](./runner.py) — Checks the recorded prefix and applies pending revisions in order.

# Driver integration

- [SQLite](../sqlite/schema_preparation.py) — Serializes baseline adoption, the revision 2 filesystem lookup index and current schema checks.
- [PostgreSQL](../postgresql/schema_preparation.py) — Coordinates revision application and filesystem index validation across pools.
