---
type: Software Module
title: Downstream MCP setup
description: Expiring administrator reviews for registration and revision-guarded shared connector updates.
---

# Files

- [authentication.py](./authentication.py) — Non-secret authentication choices and explicit replacement and removal rules.
- [inspection.py](./inspection.py) — Reads connector revisions and credential presence without loading encrypted documents.
- [models.py](./models.py) — Editable non-secret connector metadata and distinct pending, registered and closed receipts.
- [service.py](./service.py) — Idempotent preparation, cancellation and browser-only prefilling, transaction-bound approval and deletion.
- [Setup schema](../../downstream_setup_schema.py) — Durable records for setup and cross-kind key checks.
- [Management](../management/) — Ordinary shared and personal registration paths that consume reviews.
