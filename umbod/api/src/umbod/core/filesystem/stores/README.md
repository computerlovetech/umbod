---
type: Software Module
title: "Filesystem stores"
description: "Database-neutral namespace and access-policy persistence."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [access_control.py](./access_control.py) — Ownership, directory inheritance, node and principal-scoped grants and policy cleanup.
- [authorization_facts.py](./authorization_facts.py) — Bounded reads of grants, ownership and independent directories for authorization snapshots.
- [discovery.py](./discovery.py) — Coherent read-only authorization snapshots without root initialization or writer reservations.
- [discovery_events.py](./discovery_events.py) — Sanitized durable invalidation events appended within namespace and policy transactions.
- [event_codec.py](./event_codec.py) — Validated filesystem change documents and replay topic checks.
- [events.py](./events.py) — Transactional appends and bounded replay by change kind and node in the shared messaging journal.
- [exploration.py](./exploration.py) — Read-only complete ancestry and namespace-bounded ACL capture before authorized child enumeration.
- [group_grants.py](./group_grants.py) — Read-only projection of explicit group assignments over existing node ACLs and namespace policies.
- [group_usage.py](./group_usage.py) — Deletion guard for group assignments and separate ownership checks.
- [homes.py](./homes.py) — Exact issuer/user home bindings and serialized namespace, ownership and binding transactions.
- [namespace.py](./namespace.py) — Revision-checked node mutations, managed boundaries and atomic journal writes.
- [namespaces.py](./namespaces.py) — Namespace registry, private shared roots, legacy relocation, home adoption and guarded deletion in the review transaction.
- [schema.py](./schema.py) — Node and access-policy tables.
- [session.py](./session.py) — Storage failure translation.
- [sharing.py](./sharing.py) — Serialized sharing sessions with registered recipient and grant collaborators.
- [transactions.py](./transactions.py) — Combined namespace and policy writes.
- [uploads.py](./uploads.py) — Upload session table and combined publication transactions.

# Related links

- [ADR-001](../../../../../../project/architecture-records/ADR-001-backend-neutral-persistence.md) — Store ownership and application-managed persistence lifetimes.
