---
type: Software Module
title: Downstream MCP setup
description: Expiring administrator reviews for registration and revision-guarded shared connector updates.
---

# Files

- [authentication.py](./authentication.py) — Non-secret authentication choices and explicit replacement and removal rules.
- [inspection.py](./inspection.py) — Reads connector revisions and credential presence without loading encrypted documents.
- [models.py](./models.py) — Public correction commands, endpoint safeguards and browser-only details of pending shared updates.
- [service.py](./service.py) — Versioned corrections, replay, cancellation and expiry checks before discovery and at atomic approval.
- [Setup schema](../../downstream_setup_schema.py) — Stores browser corrections separately from the original proposal and its idempotency fingerprint.
- [Management](../management/) — Ordinary shared and personal registration paths that consume reviews.
