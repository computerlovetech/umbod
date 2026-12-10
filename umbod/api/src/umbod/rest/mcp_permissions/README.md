---
type: Software Module
title: Group permission administration
description: HTTP routes and request-scoped composition for group permission reads and mutations.
---

# Files

- [__init__.py](./__init__.py) — Public HTTP permission exports.
- [assignable_reads.py](./assignable_reads.py) — Catalogue preparation and deferred state reads for assignable targets.
- [dependencies.py](./dependencies.py) — Separate read and mutation composition.
- [grant_routes.py](./grant_routes.py) — Canonical admin GET for stored group grants across resource kinds.
- [routes.py](./routes.py) — Group and connector permission mutations and assignable targets.
- [schemas.py](./schemas.py) — Grant request and response validation, and assignable targets with connector icon metadata.
- [mappers.py](./mappers.py) — HTTP and domain permission conversion.

# Related links

- [ADR-009](../../../../../project/architecture-records/ADR-009-deferred-read-planning.md) — Why read-model state uses explicit scoped plans instead of implicit query interception.
- [ADR-010](../../../../../project/architecture-records/ADR-010-key-value-storage-drivers.md) — Request-cache ownership and limits on cross-request reuse.
