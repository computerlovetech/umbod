---
type: Software Module
title: "Filesystem"
description: "Storage-independent filesystem operations with separate authorization and persistence modules."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [activation.py](./activation.py) — Current and legacy filesystem consent markers and independent node-sharing controls.
- [access/](./access/README.md) — Fresh caller rights and discover-gated namespace location metadata.
- [homes/](./homes/README.md) — Stable private-by-default personal homes with optional descendant sharing.
- [authorization/](./authorization/README.md) — Session-bound actors and additive namespace, ownership and item permissions.
- [browsing/](./browsing/README.md) — Caller-aware summaries, bounded exploration and transaction-consistent visible breadcrumbs.
- [content/](./content/README.md) — Authorized streaming uploads and downloads.
- [creation/](./creation/README.md) — Authorized node creation.
- [deletion/](./deletion/README.md) — Authorized permanent single-file removal without byte deletion.
- [updates/](./updates/README.md) — Atomic authorized rename, move and metadata updates for files and directories.
- [errors.py](./errors.py) — Namespace and storage failures.
- [events/](./events/README.md) — Authorized replay of file changes and direct directory membership with opaque cursors.
- [group_grants.py](./group_grants.py) — Typed identities for explicit node ACL and namespace assignments.
- [group_policy.py](./group_policy.py) — Shared per-node group validation and canonical grant rules.
- [models.py](./models.py) — Nodes, typed owners and versioned managed item grants.
- [namespace.py](./namespace.py) — Pure namespace rules.
- [namespaces/](./namespaces/README.md) — Authoritative personal and administrator-managed shared namespaces.
- [ports.py](./ports.py) — Namespace, content and policy contracts.
- [service.py](./service.py) — Raw filesystem coordination.
- [sharing/](./sharing/README.md) — Item grants and owner-managed directory inheritance.
- [stores/](./stores/README.md) — Database-neutral namespace and policy stores.
- [target_grants.py](./target_grants.py) — Direct shared namespace assignments, group contributions and conditional grant replacement.
- [transactions.py](./transactions.py) — Combined namespace and policy transactions.
- [uploads/](./uploads/README.md) — Persisted upload lifecycle and atomic publication.

# Related links

- [Filesystem infrastructure](../../infrastructure/filesystem/README.md) — Configured composition and concrete content adapters under ADR-006.
