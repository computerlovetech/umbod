---
type: Software Module
title: Caller filesystem homes
description: Stable private filesystem roots for users and managed accounts.
---

# Files

- [__init__.py](./__init__.py) — Public contracts and service exports.

- [models.py](./models.py) — Exact issuer/user bindings to stable node identities.
- [ports.py](./ports.py) — Transactional home resolution and legacy binding storage.
- [service.py](./service.py) — Resolve the caller’s private directory for browsing and uploads.

# Related links

- [Home store](../stores/homes.py) — Typed policy lookup, user binding adoption, serialized provisioning and managed root validation.
