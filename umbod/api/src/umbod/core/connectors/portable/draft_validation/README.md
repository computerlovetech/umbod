---
type: Software Module
title: Portable draft validation
description: Offline compatibility checks for immutable Portable Connector revisions.
---

# Files

- [service.py](./service.py) — Validate an exact accessible revision, record explicit results, and bound offline validator concurrency.
- [models.py](./models.py) — Revision-tagged diagnostics and validated manifest snapshots with complete tool declarations, including output schema presence.
- [ports.py](./ports.py) — Draft compatibility inspection and service-unavailability boundary.
- [Monty adapter](../../../../infrastructure/portable_connectors/README.md) — Offline checks without running the declared handlers or granting HTTP access.
