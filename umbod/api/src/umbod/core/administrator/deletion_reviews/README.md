---
type: Software Module
title: Administrator deletion reviews
description: Durable review and single-use decisions for connector, group and shared namespace deletion.
---

# Files

- [__init__.py](./__init__.py) — Public deletion review contracts and factory.
- [models.py](./models.py) — Separate safe review details and consequences from private prepared targets.
- [service.py](./service.py) — Prepare workspace reviews atomically, reserve MCP interactions and commit reviewed deletions with their receipts.
- [schema.py](./schema.py) — Bind each confirmation purpose to its private target, public review, decision and matching receipt.
- [store.py](./store.py) — Recover active reviews by source, initiator and client and expose unfinished claims as indeterminate.
