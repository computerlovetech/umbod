---
type: Software Module
title: Filesystem namespaces
description: Personal and shared namespace contracts and caller or administrator workflows.
---

# Files

- [__init__.py](./__init__.py) — Public namespace contracts and services.
- [models.py](./models.py) — Namespace authority, management commands, shared deletion snapshots and typed rejections.
- [ports.py](./ports.py) — Registry persistence, whole-namespace management, and single-group bundle patching.
- [service.py](./service.py) — Caller discovery and issuer-bound management using coherent policy and root metadata projections.

# Related links

- [Namespace store](../stores/namespaces.py) — Serialized writes, exact group-instance guards, home adoption and in-session deletion checks.
