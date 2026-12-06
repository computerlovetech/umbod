---
type: Software Module
title: Personal OAuth authorization
description: Durable authorization attempts and the authorization workflow.
---

# Files

- [__init__.py](./__init__.py) — Public authorization exports.
- [models.py](./models.py) — Durable authorization attempts.
- [ports.py](./ports.py) — Attempt and provider contracts.
- [service.py](./service.py) — Authorization orchestration.
- [cleanup.py](./cleanup.py) — Settles failed attempt cleanup and reports secondary failures.
