---
type: Software Module
title: Agent token administration
description: Administrator-only REST management of public MCP identities, memberships and credentials.
---

# Files

- [__init__.py](./__init__.py) — Administrator router export.
- [dependencies.py](./dependencies.py) — Request-scoped credential service with shared database and administrator access providers.
- [models.py](./models.py) — Memberships, metadata and one-time secret responses.
- [route_policy.py](./route_policy.py) — Administrator boundary, no-store responses, and sanitized errors.
- [routes.py](./routes.py) — Identity edits, group memberships and credential lifecycle.
- [Group catalogue](../groups/README.md) — Registered names and immutable instance IDs for membership selection.
