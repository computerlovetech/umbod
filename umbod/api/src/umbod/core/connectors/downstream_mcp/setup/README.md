---
type: Software Module
title: Downstream MCP setup
description: Expiring administrator reviews for shared and personal downstream MCP registration.
---

# Files

- [models.py](./models.py) — Editable non-secret connector metadata and distinct pending, registered and closed receipts.
- [service.py](./service.py) — Idempotent preparation, cancellation and transaction-bound registration and deletion.
- [Setup schema](../../downstream_setup_schema.py) — Durable records for setup and cross-kind key checks.
- [Management](../management/) — Ordinary shared and personal registration paths that consume reviews.
