---
type: Software Module
title: Downstream MCP setup
description: Expiring administrator reviews for registration, shared connector updates and personal OAuth policy replacement.
---

# Files

- [authentication.py](./authentication.py) — Non-secret authentication choices and explicit replacement and removal rules.
- [inspection.py](./inspection.py) — Reads connector revisions and credential presence without loading encrypted documents.
- [models.py](./models.py) — Distinct creation, shared correction and personal replacement commands and results.
- [replacement.py](./replacement.py) — Checks target, revisions and installation identity and limits saved policy details to human review.
- [service.py](./service.py) — Reserves reviews, gates replay by owner, resolves competing decisions and retains personal receipts after deletion.
- [Setup schema](../../downstream_setup_schema.py) — Separates the original proposal fingerprint from discovery hints, corrections, review identities and saved installation details.
- [Management](../management/) — Ordinary shared and personal registration paths that consume reviews.
