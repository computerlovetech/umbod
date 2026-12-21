---
type: Software Module
title: Connector deletion reviews
description: Durable review and single-use decisions for administrator connector deletion.
---

# Files

- [__init__.py](./__init__.py) — Public deletion review contracts and factory.
- [models.py](./models.py) — Separate safe review details and consequences from private prepared targets.
- [service.py](./service.py) — Prepare workspace reviews atomically, reserve MCP interactions and commit reviewed deletions with their receipts.
- [schema.py](./schema.py) — Store the issued challenge digest, target snapshot, initiator, deciding administrator and outcome.
- [store.py](./store.py) — Recover active reviews by source, initiator and client and expose unfinished claims as indeterminate.
