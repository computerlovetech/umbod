---
type: Software Module
title: Permissions
description: Group and managed target permissions, assignable target policies and runtime authority.
---

# Files

- [__init__.py](./__init__.py) — Public permission exports.
- [authority.py](./authority.py) — Projects validated caller or administrator sources into connector grants with exact IDs, group provenance and target exposure.
- [composition.py](./composition.py) — Downstream and SDK permission catalogs and direct-only connector restrictions shared by REST and MCP.
- [catalog.py](./catalog.py) — Assignable target composition.
- [sdk.py](./sdk.py) — Individual managed capability grants without connector-wide access, independent of activation.
- [domain.py](./domain.py) — Permission targets, grants and identification of disallowed managed connector-wide additions.
- [grants.py](./grants.py) — Typed identities for connector-wide access and individual capability use.
- [factories.py](./factories.py) — Persistent permission store and registered group patcher composition.
- [management.py](./management.py) — Shared catalog validation, group patches and revision-checked replacements for eligible managed targets.
- [target_exposure.py](./target_exposure.py) — Managed provider choices, per-operation grant evidence and concurrency checks for administrator replacements.
- [notifier.py](./notifier.py) — No-op permission change notifications.
- [ports.py](./ports.py) — Permission storage, catalogue and notification contracts.
- [read_state.py](./read_state.py) — Deferred assignable publication and activation reads.
- [runtime.py](./runtime.py) — In-memory group grants and runtime access resolution.
- [stores](./stores/) — Grant persistence and scoped query builders.
- [stores/eligibility.py](./stores/eligibility.py) — Discovery generation fences, pinned SDK inventories and shared downstream eligibility inside permission transactions.
- [stores/provider_inventory.py](./stores/provider_inventory.py) — Session-local shared connector inventory with publication, activation, SDK pin and readiness checks.
- [stores/reads.py](./stores/reads.py) — Bounded connector and group-only capability reads for coherent runtime snapshots, including groups without grants.
- [stores/service.py](./stores/service.py) — Atomic grant and revision-checked connector exposure changes for registered groups.
- [stores/capability_grants.py](./stores/capability_grants.py) — Exact grant changes and revisions scoped by recipient kind and ID.
- [stores/connector_grants.py](./stores/connector_grants.py) — Connector and capability grant checks inside deletion transactions.
- [stores/grant_reader.py](./stores/grant_reader.py) — Ordered connector and capability permissions shared by the group store and administrator snapshots.

# Related links

- [ADR-009](../../../../../project/architecture-records/ADR-009-deferred-read-planning.md) — Planned projections are not mutation or invocation authority.
