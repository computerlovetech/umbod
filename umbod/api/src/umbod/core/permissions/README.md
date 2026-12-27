---
type: Software Module
title: Permissions
description: Group permission contracts, assignable target policies and persisted grants.
---

# Files

- [__init__.py](./__init__.py) — Public permission exports.
- [composition.py](./composition.py) — Downstream and SDK permission catalogs and direct-only connector restrictions shared by REST and MCP.
- [catalog.py](./catalog.py) — Assignable target composition.
- [sdk.py](./sdk.py) — Individual managed capability grants without connector-wide access, independent of activation.
- [domain.py](./domain.py) — Permission targets, grants and identification of disallowed managed connector-wide additions.
- [grants.py](./grants.py) — Typed identities for connector-wide access and individual capability use.
- [factories.py](./factories.py) — Persistent permission store and group-instance reader and patcher composition.
- [management.py](./management.py) — Catalog eligibility, legacy registration and exact group-instance patching.
- [notifier.py](./notifier.py) — No-op permission change notifications.
- [ports.py](./ports.py) — Permission storage, catalogue and notification contracts.
- [read_state.py](./read_state.py) — Deferred assignable publication and activation reads.
- [runtime.py](./runtime.py) — In-memory group grants and runtime access resolution.
- [stores](./stores/) — Grant persistence and scoped query builders.
- [stores/service.py](./stores/service.py) — Atomic grant and revision-checked connector exposure changes for registered groups.
- [stores/connector_grants.py](./stores/connector_grants.py) — Connector and capability grant checks inside deletion transactions.
- [stores/grant_reader.py](./stores/grant_reader.py) — Explicit grants from legacy rows for a validated group instance within a read snapshot.

# Related links

- [ADR-009](../../../../../project/architecture-records/ADR-009-deferred-read-planning.md) — Planned projections are not mutation or invocation authority.
