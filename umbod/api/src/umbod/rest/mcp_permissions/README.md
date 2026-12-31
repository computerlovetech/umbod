---
type: Software Module
title: Permission target administration
description: HTTP routes and request-scoped composition for group-instance updates, recipient policies and grant replacements.
---

# Files

- [__init__.py](./__init__.py) — Public HTTP permission exports.
- [Identity directory](../identity_directory/README.md) — Search profiles with GET /identity-directory/users or select an exact recipient with GET /identity-directory/users/{user_id}.
- [target_grant_routes.py](./target_grant_routes.py) — Shared domain reads, group patches and recipient replacements under the registered target policy.
- [target_grant_models.py](./target_grant_models.py) — Group and replacement views, strict write contracts and response-only access evidence.
- [target_grant_policy.py](./target_grant_policy.py) — Administrator boundary, no-store responses and sanitized permission errors.
- [assignable_reads.py](./assignable_reads.py) — Catalogue preparation and deferred state reads for assignable targets.
- [dependencies.py](./dependencies.py) — Scope the target catalogue and recipient selection to the administrator and compose grant services.
- [Shared grant commands](../../core/administrator/grants/patches.py) — Exact assignment, connector batch, and revision-checked namespace commands.
- [routes.py](./routes.py) — Assignable connector and capability inventory independent of recipient policies.
- [schemas.py](./schemas.py) — Required exposure defaults, revisions and Direct-only restrictions for connectors, plus capability descriptions.
- [mappers.py](./mappers.py) — HTTP and domain permission conversion.

# Related links

- [ADR-009](../../../../../project/architecture-records/ADR-009-deferred-read-planning.md) — Why read-model state uses explicit scoped plans instead of implicit query interception.
- [ADR-010](../../../../../project/architecture-records/ADR-010-key-value-storage-drivers.md) — Request-cache ownership and limits on cross-request reuse.
