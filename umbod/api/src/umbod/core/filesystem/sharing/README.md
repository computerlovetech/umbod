---
type: Software Module
title: "Filesystem sharing"
description: "Caller-authorized group, observed-user and managed recipient sharing with combined browsing summaries."
---

# Files

- [__init__.py](./__init__.py) — Public sharing contracts and errors.
- [directory.py](./directory.py) — Issuer-scoped observed user lookups and registered managed recipient discovery in the authorized session.
- [errors.py](./errors.py) — Invalid recipients, protected collisions and unavailable issuer configuration.
- [models.py](./models.py) — Typed recipients, scoped recipient search, additive commands, summaries and policy views.
- [ports.py](./ports.py) — Sharing operations and session-bound recipient and grant collaborators.
- [projection.py](./projection.py) — Typed bindings, protected recipients and whole-policy revisions across grants, eligibility and inheritance.
- [service.py](./service.py) — Read-only recipient search, independently authorized grant changes and owner-only inheritance updates.

# Related links

- [Group policy rules](../group_policy.py) — Per-node group validation and grant canonicalization.
- [Sharing persistence](../stores/sharing.py) — Session-bound recipient directories, batched summary reads and serialized grant writes.
