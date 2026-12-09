---
type: Software Module
title: "Group administration"
description: "REST delivery for shared group catalogue registration and usage-checked deletion."
---

# Files

- [__init__.py](./__init__.py) — Package exports.
- [deps.py](./deps.py) — Request-local catalogue composition.
- [deletion.py](./deletion.py) — Shared HTTP mapping for transactional deletion policy failures.
- [routes.py](./routes.py) — Metadata listing, legacy registration, revision-checked path/body updates, and exact-ID deletion.
