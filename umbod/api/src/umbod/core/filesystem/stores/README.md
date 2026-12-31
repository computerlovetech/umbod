---
type: Software Module
title: "Filesystem stores"
description: "Database-neutral namespace and access-policy persistence."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [access_control.py](./access_control.py) — Check group registrations for ownership and grants, resolve directory inheritance and retire managed accounts across issuers.
- [authorization_facts.py](./authorization_facts.py) — Batched lineage, exact principal ACLs, independent directories and ownership reads for authorization.
- [discovery.py](./discovery.py) — Coherent read-only authorization snapshots without root initialization or writer reservations.
- [discovery_events.py](./discovery_events.py) — Sanitized durable invalidation events appended within namespace and policy transactions.
- [event_codec.py](./event_codec.py) — Validated filesystem change documents and replay topic checks.
- [events.py](./events.py) — Transactional appends and bounded replay by change kind and node in the shared messaging journal.
- [exploration.py](./exploration.py) — Read-only complete ancestry and namespace-bounded ACL capture before authorized child enumeration.
- [group_grants.py](./group_grants.py) — Read-only projection of explicit group assignments over existing node ACLs and namespace policies.
- [group_usage.py](./group_usage.py) — Deletion guard for group assignments and separate ownership checks.
- [homes.py](./homes.py) — Serialized personal root provisioning with typed owner validation and separate user bindings.
- [namespace.py](./namespace.py) — Revision-checked node mutations, managed boundaries and atomic journal writes.
- [namespaces.py](./namespaces.py) — Serialized metadata and group access changes, shared root verification, home adoption and reviewed deletion.
- [schema.py](./schema.py) — Node and policy tables with index checks and strict decoding of legacy and current managed rights.
- [session.py](./session.py) — Storage failure translation.
- [sharing.py](./sharing.py) — Serialized sharing sessions with registered recipient and grant collaborators.
- [transactions.py](./transactions.py) — Read-only namespace and policy snapshots and serialized writes with root initialization.
- [uploads.py](./uploads.py) — Upload session table and combined publication transactions.

# Related links

- [ADR-001](../../../../../../project/architecture-records/ADR-001-backend-neutral-persistence.md) — Store ownership and application-managed persistence lifetimes.
