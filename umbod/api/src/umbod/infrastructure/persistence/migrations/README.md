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
- [skill_grants.py](./skill_grants.py) — Converts revision 14 group skills to canonical explicit assignments and rejects orphan skills and conflicting opt-ins.
- [grant_scopes.py](./grant_scopes.py) — Revision 16 validates grant identities and derives source scopes without resolving targets or publications.
- [grant_targets.py](./grant_targets.py) — Revision 14 validates legacy identities and normalizes exact assignments and empty revisions.
- [agent_identities.py](./agent_identities.py) — Revision 13 validates legacy agent credentials and preserves their exact group instances.

# Driver integration

- [SQLite](../sqlite/schema_preparation.py) — Serializes baseline adoption, the revision 2 filesystem lookup index and current schema checks.
- [PostgreSQL](../postgresql/schema_preparation.py) — Coordinates revision application and filesystem index validation across pools.
