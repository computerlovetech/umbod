---
type: Software Module
title: Filesystem namespaces
description: Personal and shared namespace contracts and caller or administrator workflows.
---

# Files

- [__init__.py](./__init__.py) — Public namespace contracts and services.
- [models.py](./models.py) — Namespace authority, shared namespace management commands, and write and deletion outcomes.
- [ports.py](./ports.py) — Registry persistence, whole-namespace management, and single-group bundle patching.
- [service.py](./service.py) — Caller discovery and issuer-bound management using coherent policy and root metadata projections.

# Related links

- [Namespace store](../stores/namespaces.py) — Serialized namespace writes, exact group-instance guards, and home adoption.
