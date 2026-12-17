---
type: Software Module
title: Group permission administration
description: HTTP routes and request-scoped composition for group permission reads and mutations.
---

# Files

- [__init__.py](./__init__.py) — Public HTTP permission exports.
- [assignable_reads.py](./assignable_reads.py) — Catalogue preparation and deferred state reads for assignable targets.
- [dependencies.py](./dependencies.py) — Separate read and mutation composition.
- [grant_routes.py](./grant_routes.py) — Canonical admin grant catalogue with the group instance token from the same snapshot.
- [grant_patch_routes.py](./grant_patch_routes.py) — Shared PATCH for skill grants, atomic connector grants and group exposure overrides, and shared namespace access.
- [grant_patch_models.py](./grant_patch_models.py) — Exact assignment, connector batch, and revision-checked namespace commands.
- [grant_patch_dependencies.py](./grant_patch_dependencies.py) — Group grant authorization and request-scoped domain composition.
- [grant_headers.py](./grant_headers.py) — Opaque group instance token used to reject writes to replaced groups.
- [routes.py](./routes.py) — Assignable connector and capability targets with optional exposure revisions, policies and direct-only restrictions.
- [schemas.py](./schemas.py) — Grant request and response validation, and assignable targets with connector icon metadata.
- [mappers.py](./mappers.py) — HTTP and domain permission conversion.

# Related links

- [ADR-009](../../../../../project/architecture-records/ADR-009-deferred-read-planning.md) — Why read-model state uses explicit scoped plans instead of implicit query interception.
- [ADR-010](../../../../../project/architecture-records/ADR-010-key-value-storage-drivers.md) — Request-cache ownership and limits on cross-request reuse.
