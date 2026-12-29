---
type: Software Module
title: "Filesystem sharing"
description: "Caller-authorized group and observed-user sharing with combined browsing summaries."
---

# Files

- [__init__.py](./__init__.py) — Public sharing contracts and errors.
- [errors.py](./errors.py) — Invalid recipients, protected collisions and unavailable issuer configuration.
- [models.py](./models.py) — Typed recipients, scoped recipient search, additive commands, summaries and policy views.
- [ports.py](./ports.py) — Sharing operations and session-bound recipient and grant collaborators.
- [projection.py](./projection.py) — Recipient views, owner editability and whole-policy revisions across grants and inheritance.
- [service.py](./service.py) — Authorized recipient search, grant changes and separate owner-only inheritance updates.

# Related links

- [Group policy rules](../group_policy.py) — Per-node group validation and grant canonicalization.
- [Sharing persistence](../stores/sharing.py) — Collaborators composed from one serialized database session.
