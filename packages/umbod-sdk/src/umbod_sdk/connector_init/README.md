---
type: Software Module
title: Connector initialization
description: Planning and applying connector scaffolding within an existing Hatchling project.
---

# Files

- [__init__.py](./__init__.py) — Public planning interface.
- [adapters.py](./adapters.py) — Project file operations and non-atomic apply failures.
- [cli.py](./cli.py) — Connector init command.
- [models.py](./models.py) — Requests and plans.
- [port.py](./port.py) — Project file contract.
- [service.py](./service.py) — Plans a connector entry, descriptor and wheel changes, then rechecks the preview before applying.

# Related links

- [ADR-003](../../../../../umbod/project/architecture-records/ADR-003-umbod-specific-connector-cli.md) — SDK connector CLI scope.
