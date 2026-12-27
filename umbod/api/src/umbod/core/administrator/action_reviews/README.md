---
type: Software Module
title: Administrator action reviews
description: Durable review and single-use decisions for deletions, provider group mapping resets and all SDK workspace configuration saves.
---

# Files

- [__init__.py](./__init__.py) — Public action review contracts and factory.
- [batch.py](./batch.py) — Claim actor-bound saves for offline validation, resolve cancellation or expiry and commit the reviewed configuration with its receipt.
- [models.py](./models.py) — Separate safe review details and consequences from private prepared targets.
- [service.py](./service.py) — Prepare workspace reviews atomically, reserve MCP interactions and commit reviewed actions with their receipts.
- [schema.py](./schema.py) — Bind each confirmation purpose to its private target, public review, decision and matching receipt.
- [store.py](./store.py) — Recover active reviews by source, initiator and client and expose unfinished claims as indeterminate.
