---
type: Software Module
title: Provider group mappings
description: Provider value to Umbod group mappings and their independent settings storage.
---

# Files

- [__init__.py](./__init__.py) — Public types and service composition.
- [models.py](./models.py) — Exact mapping pairs, guarded commands, revisioned snapshots and indexed rejections.
- [changes.py](./changes.py) — Canonical snapshot revisions, strict ordered edits and registered target validation.
- [ports.py](./ports.py) — Read and revision-guarded update contracts.
- [service.py](./service.py) — Administrator access and reset review.
- [schema.py](./schema.py) — Independent singleton and rule codec.
- [store.py](./store.py) — Serialized revision checks and atomic override writes.
- [group_deletion.py](./group_deletion.py) — Checks saved mapping targets in the group deletion transaction.
