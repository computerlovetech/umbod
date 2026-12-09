---
type: Software Module
title: Provider group mappings
description: Provider value to Umbod group mappings and their independent settings storage.
---

# Files

- [__init__.py](./__init__.py) — Public types and service composition.
- [models.py](./models.py) — Validated ordered rules, source-aware results, and indexed write rejections.
- [ports.py](./ports.py) — Read-only defaults and whole-list override contracts.
- [service.py](./service.py) — Administrator operations and default precedence.
- [schema.py](./schema.py) — Independent singleton and rule codec.
- [store.py](./store.py) — Serialized writes and registered-target checks.
- [group_deletion.py](./group_deletion.py) — Checks saved mapping targets in the group deletion transaction.
