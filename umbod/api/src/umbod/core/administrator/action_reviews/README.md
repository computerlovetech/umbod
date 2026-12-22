---
type: Software Module
title: Administrator action reviews
description: Durable review and single-use decisions for deletions, provider group mapping resets and workspace configuration changes that remove portable bindings.
---

# Files

- [__init__.py](./__init__.py) — Public action review contracts and factory.
- [batch.py](./batch.py) — Claim actor-bound workspace saves before external validation and commit the reviewed configuration and receipt together.
- [models.py](./models.py) — Separate safe review details and consequences from private prepared targets.
- [service.py](./service.py) — Prepare workspace reviews atomically, reserve MCP interactions and commit reviewed actions with their receipts.
- [schema.py](./schema.py) — Bind each confirmation purpose to its private target, public review, decision and matching receipt.
- [store.py](./store.py) — Recover active reviews by source, initiator and client and expose unfinished claims as indeterminate.
